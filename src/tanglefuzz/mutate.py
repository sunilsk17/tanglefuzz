"""Concurrency mutation operators: inject races into correct programs.

Mutation analysis seeds known faults and measures what fraction of them a tester
finds ("kills"). Here the faults are concurrency faults, and the correct programs are
the fixed twins of AgentSCTBench. Each operator undoes one kind of synchronization
that a twin relies on:

=====================  ====================================================================
``RemoveLock``         ``async with lock:`` / ``with lock:`` -> its body
``RemoveLockAndTxn``   the same, and also drop the ``tf.transaction`` blocks inside it, so
                       the history checkers lose the transaction boundaries too
``SplitRMW``           insert a scheduling point between a read of shared state and a
                       later write (check-then-act, read-modify-write)
``AliasState``         collapse a per-key or per-instance object onto one shared object
``Parallelize``        sequential awaits (or a loop of awaits) -> ``asyncio.gather``
``DropGuard``          drop an idempotency, dedup or re-check guard
``ReorderCommitPersist``  move an effect after the persist or signal that follows it
``DropShield``         ``asyncio.shield(x)`` -> ``x``
``DropReducer``        ``Annotated[T, reducer]`` -> ``T`` (LangGraph state channels)
``DropTransaction``    control: drop ``tf.transaction`` blocks only. The program behaves
                       the same; the checkers see less. A kill here is a false alarm.
=====================  ====================================================================

The mutator works on the stdlib :mod:`ast` (``ast.unparse``), one edit per mutant. A
mutant is the whole module's source with one edit; :meth:`Mutant.load` executes it as a
fresh module (its own name, registered in ``sys.modules`` and ``linecache``) with the
original package, so imports resolve as they do for the original. Only the target
function and the module-level functions it reaches are mutated.

The scheduling point that ``SplitRMW`` inserts is ``await asyncio.sleep(0)`` followed by
a ``route`` gate: on a stock event loop it is the usual yield, and under tanglefuzz it is
a point where the controller may switch tasks (``sleep(0)`` alone is not one).
"""

from __future__ import annotations

import ast
import builtins
import copy
import itertools
import linecache
import sys
import types
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from typing import Any, ClassVar, NamedTuple

FuncDef = ast.FunctionDef | ast.AsyncFunctionDef
OPAQUE = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)
COMPOUND = (
    ast.If,
    ast.For,
    ast.AsyncFor,
    ast.While,
    ast.With,
    ast.AsyncWith,
    ast.Try,
    ast.Match,
    *OPAQUE,
)
BUILTINS = frozenset(dir(builtins))

ASYNCIO = "_tf_mut_asyncio"
YIELD = "_tf_mut_yield"
YIELD_SYNC = "_tf_mut_yield_sync"
ALIAS = "_tf_mut_alias"
TMP = "_tf_mut_tmp"
SHARED = "_tf_mut_shared"
YIELD_KEY = "mutant.yield"

PRELUDE = f"""
import asyncio as {ASYNCIO}
import tanglefuzz as _tf_mut


async def {YIELD}() -> None:
    await {ASYNCIO}.sleep(0)
    await _tf_mut.gate(_tf_mut.GateKind.ROUTE, {YIELD_KEY!r})


def {YIELD_SYNC}() -> None:
    _tf_mut.gate_sync(_tf_mut.GateKind.ROUTE, {YIELD_KEY!r})


def {ALIAS}(container, key):
    if isinstance(container, dict) and container:
        return next(iter(container))
    return key
"""

READ_ATTRS = frozenset({"get", "aget", "get_state", "search", "get_all", "peek"})
WRITE_ATTRS = frozenset(
    {
        "set",
        "aput",
        "put",
        "poke",
        "set_state",
        "update",
        "add",
        "append",
        "extend",
        "insert",
        "pop",
        "remove",
        "discard",
        "debit",
        "tool_commit",
        "tool_start",
        "response_received",
        "cancel_acked",
        "persisted",
        "write",
        "send_message",
        "yield_output",
    }
)
KEYED_ATTRS = frozenset(
    {"get", "set", "aget", "aput", "get_state", "set_state", "setdefault", "pop", "peek", "poke"}
)
# Awaited calls that are already scheduling points: inserting a yield next to one, or
# running one in parallel, changes nothing.
GATE_CALLS = frozenset({"gate", "_think", "sleep", YIELD})
SCOPES = frozenset({"CancelScope", "move_on_after", "fail_after"})
PERSIST_WORDS = ("persist", "checkpoint", "save", "snapshot_taken")
SIGNAL_WORDS = ("done", "ready", "status", "flag", "signal")
EFFECT_WORDS = ("commit", "send", "invoice", "charge", "effect")


# ---------------------------------------------------------------------------
# Small AST helpers


def _src(node: ast.AST) -> str:
    return ast.unparse(ast.fix_missing_locations(node))


def _call_name(call: ast.Call) -> str:
    func = call.func
    if isinstance(func, ast.Attribute):
        return func.attr
    if isinstance(func, ast.Name):
        return func.id
    return ""


def _walk_local(node: ast.AST) -> Iterator[ast.AST]:
    """``ast.walk`` that does not enter function, lambda or class bodies (they run
    elsewhere) or annotations (they never run)."""
    todo: list[ast.AST] = [node]
    while todo:
        current = todo.pop(0)
        yield current
        if isinstance(current, OPAQUE):
            continue
        for child in ast.iter_child_nodes(current):
            if isinstance(current, ast.AnnAssign) and child is current.annotation:
                continue
            todo.append(child)


def _walk_stmts(stmts: Sequence[ast.stmt]) -> Iterator[ast.AST]:
    for stmt in stmts:
        yield from _walk_local(stmt)


def _root_name(node: ast.expr) -> str | None:
    while isinstance(node, ast.Attribute | ast.Subscript | ast.Call):
        node = node.func if isinstance(node, ast.Call) else node.value
    return node.id if isinstance(node, ast.Name) else None


def _is_gate_await(stmt: ast.stmt) -> bool:
    return (
        isinstance(stmt, ast.Expr)
        and isinstance(stmt.value, ast.Await)
        and isinstance(stmt.value.value, ast.Call)
        and _call_name(stmt.value.value) in GATE_CALLS
    ) or (
        isinstance(stmt, ast.Expr)
        and isinstance(stmt.value, ast.Call)
        and _call_name(stmt.value) == YIELD_SYNC
    )


def _local_names(fn: FuncDef) -> set[str]:
    """Names bound in ``fn`` itself (arguments and assignments), minus ``nonlocal`` and
    ``global`` ones."""
    args = fn.args
    names = {a.arg for a in [*args.posonlyargs, *args.args, *args.kwonlyargs]}
    if args.vararg:
        names.add(args.vararg.arg)
    if args.kwarg:
        names.add(args.kwarg.arg)
    free: set[str] = set()
    for node in _walk_stmts(fn.body):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store | ast.Del):
            names.add(node.id)
        elif isinstance(node, ast.Nonlocal | ast.Global):
            free.update(node.names)
    for stmt in fn.body:  # nested defs bind their name here
        if isinstance(stmt, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            names.add(stmt.name)
        for node in _walk_local(stmt):
            for child in ast.iter_child_nodes(node):
                if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
                    names.add(child.name)
    return names - free


@dataclass
class Ctx:
    """Where a statement list sits: its enclosing function and that function's names."""

    module_names: frozenset[str]  # names bound at module level (imports, functions)
    function: FuncDef
    qualname: str
    local: set[str]

    @property
    def is_async(self) -> bool:
        return isinstance(self.function, ast.AsyncFunctionDef)

    def shared_name(self, name: str | None) -> bool:
        return (
            name is not None
            and name not in self.local
            and name not in self.module_names
            and name not in BUILTINS
        )

    def reads(self, node: ast.AST) -> bool:
        """Does ``node`` read shared state (a get-like call, or an index into a name
        from an enclosing scope)?"""
        receivers: set[int] = set()  # d[k].method(): an object lookup, not a data read
        for sub in _walk_local(node):
            if isinstance(sub, ast.Attribute):
                receivers.add(id(sub.value))
            if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Attribute):
                if sub.func.attr in READ_ATTRS:
                    return True
            elif (
                isinstance(sub, ast.Subscript)
                and isinstance(sub.ctx, ast.Load)
                and id(sub) not in receivers
                and self._shared_container(sub.value)
            ):
                return True
        return False

    def writes(self, node: ast.AST) -> bool:
        for sub in _walk_local(node):
            if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Attribute):
                if sub.func.attr in WRITE_ATTRS:
                    return True
            elif isinstance(sub, ast.Subscript | ast.Attribute) and isinstance(
                sub.ctx, ast.Store | ast.Del
            ):
                if isinstance(sub, ast.Subscript) and self._shared_container(sub.value):
                    return True
                if isinstance(sub, ast.Attribute) and isinstance(sub.value, ast.Attribute):
                    return True
        return False

    def _shared_container(self, value: ast.expr) -> bool:
        if isinstance(value, ast.Attribute):  # x.state[...], self.data[...]
            return _root_name(value) not in self.module_names  # not module.generic[T]
        return isinstance(value, ast.Name) and self.shared_name(value.id)


class Block(NamedTuple):
    """A statement list, its context, and the statements that run after it in the
    enclosing blocks of the same function (its continuation)."""

    stmts: list[ast.stmt]
    ctx: Ctx
    after: list[ast.stmt]


def _function_blocks(fn: FuncDef, qualname: str, module_names: frozenset[str]) -> Iterator[Block]:
    """Every statement list inside ``fn`` (nested functions included), with its context."""
    ctx = Ctx(module_names, fn, qualname, _local_names(fn))
    yield from _blocks(fn.body, ctx, module_names, [])


def _blocks(
    stmts: list[ast.stmt], ctx: Ctx, module_names: frozenset[str], after: list[ast.stmt]
) -> Iterator[Block]:
    yield Block(stmts, ctx, after)
    for i, stmt in enumerate(stmts):
        rest = [*stmts[i + 1 :], *after]
        if isinstance(stmt, ast.FunctionDef | ast.AsyncFunctionDef):
            yield from _function_blocks(stmt, f"{ctx.qualname}.{stmt.name}", module_names)
            continue
        if isinstance(stmt, ast.ClassDef):
            for inner in stmt.body:
                if isinstance(inner, ast.FunctionDef | ast.AsyncFunctionDef):
                    name = f"{ctx.qualname}.{stmt.name}.{inner.name}"
                    yield from _function_blocks(inner, name, module_names)
            continue
        for name in ("body", "orelse", "finalbody"):
            sub = getattr(stmt, name, None)
            if isinstance(sub, list) and sub and isinstance(sub[0], ast.stmt):
                yield from _blocks(sub, ctx, module_names, rest)
        for handler in getattr(stmt, "handlers", []) or []:
            yield from _blocks(handler.body, ctx, module_names, rest)
        for case in getattr(stmt, "cases", []) or []:
            yield from _blocks(case.body, ctx, module_names, rest)


# ---------------------------------------------------------------------------
# Operators


@dataclass
class Edit:
    """One candidate mutation in a parsed tree: ``apply`` edits the tree in place and
    returns the new source of the edited construct."""

    node: ast.AST  # for the location
    qualname: str
    apply: Callable[[], str]


class Operator:
    name: ClassVar[str]
    description: ClassVar[str]
    control: ClassVar[bool] = False  # changes what is observed, not what runs

    def edits(self, blocks: Sequence[Block]) -> list[Edit]:
        raise NotImplementedError


def _is_lock_item(item: ast.withitem) -> bool:
    text = _src(item.context_expr).lower()
    return "lock" in text and "transaction" not in text and item.optional_vars is None


def _is_txn_item(item: ast.withitem) -> bool:
    expr = item.context_expr
    return isinstance(expr, ast.Call) and _call_name(expr) == "transaction"


def _splice(block: list[ast.stmt], index: int, new: list[ast.stmt]) -> str:
    block[index : index + 1] = new or [ast.Pass()]
    return "\n".join(_src(s) for s in new) if new else "pass"


def _strip_items(
    block: list[ast.stmt], stmt: ast.With | ast.AsyncWith, drop: Callable[[ast.withitem], bool]
) -> str:
    kept = [i for i in stmt.items if not drop(i)]
    if kept:
        stmt.items = kept
        return _src(stmt)
    return _splice(block, block.index(stmt), stmt.body)


class RemoveLock(Operator):
    name = "RemoveLock"
    description = "remove an `async with lock:` / `with lock:` block, keeping its body"

    def edits(self, blocks: Sequence[Block]) -> list[Edit]:
        out: list[Edit] = []
        for block, ctx, _after in blocks:
            for stmt in block:
                if isinstance(stmt, ast.With | ast.AsyncWith) and any(
                    _is_lock_item(i) for i in stmt.items
                ):
                    out.append(Edit(stmt, ctx.qualname, self._fn(block, stmt)))
        return out

    def _fn(self, block: list[ast.stmt], stmt: ast.With | ast.AsyncWith) -> Callable[[], str]:
        return lambda: _strip_items(block, stmt, _is_lock_item)


def _drop_transactions(stmts: list[ast.stmt]) -> int:
    """Remove every ``with tf.transaction(...)`` in ``stmts`` (recursively, not into
    nested functions), keeping bodies. Returns how many were removed."""
    removed = 0
    i = 0
    while i < len(stmts):
        stmt = stmts[i]
        if isinstance(stmt, ast.With | ast.AsyncWith) and any(_is_txn_item(x) for x in stmt.items):
            removed += 1
            kept = [x for x in stmt.items if not _is_txn_item(x)]
            if kept:
                stmt.items = kept
            else:
                stmts[i : i + 1] = stmt.body
                continue
        for name in ("body", "orelse", "finalbody"):
            sub = getattr(stmts[i], name, None)
            if (
                not isinstance(stmts[i], ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef)
                and isinstance(sub, list)
                and sub
                and isinstance(sub[0], ast.stmt)
            ):
                removed += _drop_transactions(sub)
        i += 1
    return removed


def _has_transaction(stmts: list[ast.stmt]) -> bool:
    return any(isinstance(n, ast.withitem) and _is_txn_item(n) for n in _walk_stmts(stmts))


class RemoveLockAndTxn(Operator):
    name = "RemoveLockAndTxn"
    description = (
        "remove a lock and the `tf.transaction` blocks inside it (the checkers lose the "
        "transaction boundaries)"
    )

    def edits(self, blocks: Sequence[Block]) -> list[Edit]:
        out: list[Edit] = []
        for block, ctx, _after in blocks:
            for stmt in block:
                if (
                    isinstance(stmt, ast.With | ast.AsyncWith)
                    and any(_is_lock_item(i) for i in stmt.items)
                    and _has_transaction(stmt.body)
                ):
                    out.append(Edit(stmt, ctx.qualname, self._fn(block, stmt)))
        return out

    def _fn(self, block: list[ast.stmt], stmt: ast.With | ast.AsyncWith) -> Callable[[], str]:
        def apply() -> str:
            _drop_transactions(stmt.body)
            return _strip_items(block, stmt, _is_lock_item)

        return apply


class DropTransaction(Operator):
    name = "DropTransaction"
    description = "control: drop a `tf.transaction` block (instrumentation only)"
    control = True

    def edits(self, blocks: Sequence[Block]) -> list[Edit]:
        out: list[Edit] = []
        for block, ctx, _after in blocks:
            for stmt in block:
                if isinstance(stmt, ast.With | ast.AsyncWith) and any(
                    _is_txn_item(i) for i in stmt.items
                ):
                    out.append(Edit(stmt, ctx.qualname, self._fn(block, stmt)))
        return out

    def _fn(self, block: list[ast.stmt], stmt: ast.With | ast.AsyncWith) -> Callable[[], str]:
        return lambda: _strip_items(block, stmt, _is_txn_item)


def _yield_stmt(ctx: Ctx) -> ast.stmt:
    call = ast.Call(ast.Name(YIELD if ctx.is_async else YIELD_SYNC, ast.Load()), [], [])
    return ast.Expr(ast.Await(call) if ctx.is_async else call)


class SplitRMW(Operator):
    name = "SplitRMW"
    description = (
        "insert a scheduling point between a read of shared state and a later write "
        "(split an atomic check-then-act or read-modify-write)"
    )

    def edits(self, blocks: Sequence[Block]) -> list[Edit]:
        out: list[Edit] = []
        for block, ctx, after in blocks:
            for i, stmt in enumerate(block):
                compound = isinstance(stmt, COMPOUND)
                guard = (
                    isinstance(stmt, ast.If)
                    and not stmt.orelse
                    and _early_exit(stmt.body)
                    and ctx.reads(stmt.test)
                )
                rest = [*block[i + 1 :], *after]
                # (iii) one statement that reads and writes: split it in two
                if not compound and ctx.reads(stmt) and ctx.writes(stmt):
                    split = self._split(stmt, ctx)
                    if split is not None:
                        out.append(Edit(stmt, ctx.qualname, self._replace(block, stmt, split)))
                        continue
                # (ii) if <reads shared>: <writes> -> yield at the start of the body
                if (
                    isinstance(stmt, ast.If)
                    and ctx.reads(stmt.test)
                    and any(ctx.writes(s) for s in stmt.body)
                    and not _is_gate_await(stmt.body[0])
                ):
                    out.append(Edit(stmt, ctx.qualname, self._prepend(stmt.body, ctx, stmt)))
                # (i) a read (or a guard that reads), then a later write -> yield after it
                if (
                    ((not compound and ctx.reads(stmt)) or guard)
                    and any(ctx.writes(s) for s in rest)
                    and not _is_gate_await(rest[0])
                ):
                    out.append(Edit(stmt, ctx.qualname, self._after(block, stmt, ctx)))
        return out

    @staticmethod
    def _split(stmt: ast.stmt, ctx: Ctx) -> list[ast.stmt] | None:
        def tmp(store: bool = False) -> ast.Name:
            return ast.Name(TMP, ast.Store() if store else ast.Load())

        if isinstance(stmt, ast.Assign) and ctx.reads(stmt.value):
            first = ast.Assign([tmp(True)], stmt.value)
            return [first, _yield_stmt(ctx), ast.Assign(stmt.targets, tmp())]
        if isinstance(stmt, ast.AugAssign) and isinstance(
            stmt.target, ast.Subscript | ast.Attribute
        ):
            load = copy.deepcopy(stmt.target)
            load.ctx = ast.Load()
            first = ast.Assign([tmp(True)], ast.BinOp(load, stmt.op, stmt.value))
            return [first, _yield_stmt(ctx), ast.Assign([stmt.target], tmp())]
        if not isinstance(stmt, ast.Expr):
            return None
        stmt = copy.deepcopy(stmt)
        call = stmt.value.value if isinstance(stmt.value, ast.Await) else stmt.value
        if isinstance(call, ast.Call):
            for j, arg in enumerate(call.args):
                if ctx.reads(arg):
                    first = ast.Assign([tmp(True)], arg)
                    call.args[j] = tmp()
                    return [first, _yield_stmt(ctx), stmt]
        return None

    @staticmethod
    def _replace(block: list[ast.stmt], stmt: ast.stmt, new: list[ast.stmt]) -> Callable[[], str]:
        return lambda: _splice(block, block.index(stmt), new)

    @staticmethod
    def _prepend(body: list[ast.stmt], ctx: Ctx, anchor: ast.If) -> Callable[[], str]:
        def apply() -> str:
            body.insert(0, _yield_stmt(ctx))
            return _src(anchor)

        return apply

    @staticmethod
    def _after(block: list[ast.stmt], stmt: ast.stmt, ctx: Ctx) -> Callable[[], str]:
        def apply() -> str:
            new = _yield_stmt(ctx)
            block.insert(block.index(stmt) + 1, new)
            return f"{_src(stmt)}\n{_src(new)}"

        return apply


class AliasState(Operator):
    name = "AliasState"
    description = (
        "collapse per-key state or a per-instance object onto one shared one "
        '(f"n:{name}" -> "n:", d[k] -> d[first key], two f() -> one f())'
    )

    def edits(self, blocks: Sequence[Block]) -> list[Edit]:
        """One edit per key template (every ``f"n:{name}"`` in scope becomes ``"n:"``)
        or per container indexed by a variable (every ``d[k]`` becomes ``d[first key]``),
        plus one per repeated constructor call."""
        groups: dict[str, tuple[Ctx, list[tuple[ast.AST, str]]]] = {}
        seen: set[int] = set()
        out: list[Edit] = []
        for block, ctx, _after in blocks:
            for node in _walk_stmts(block):
                if id(node) in seen:
                    continue
                seen.add(id(node))
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr in KEYED_ATTRS
                    and node.args
                    and self._aliasable_key(node.args[0])
                ):
                    key = f"key {_src(node.args[0])}"
                    groups.setdefault(key, (ctx, []))[1].append((node, "arg"))
                elif isinstance(node, ast.Subscript) and self._aliasable_key(node.slice):
                    key = f"key {_src(node.slice)}"
                    groups.setdefault(key, (ctx, []))[1].append((node, "slice"))
                elif (
                    isinstance(node, ast.Subscript)
                    and isinstance(node.slice, ast.Name)
                    and isinstance(node.value, ast.Name)
                    and ctx.shared_name(node.value.id)
                ):
                    key = f"name {node.value.id}"
                    groups.setdefault(key, (ctx, []))[1].append((node, "alias"))
            if block is ctx.function.body:
                out.extend(self._instances(block, ctx))
        for ctx, sites in groups.values():
            out.append(Edit(sites[0][0], ctx.qualname, self._group(sites)))
        return out

    def _group(self, sites: list[tuple[ast.AST, str]]) -> Callable[[], str]:
        def apply() -> str:
            for node, how in sites:
                if how == "arg":
                    assert isinstance(node, ast.Call)
                    node.args[0] = self._constant(node.args[0])
                elif how == "slice":
                    assert isinstance(node, ast.Subscript)
                    node.slice = self._constant(node.slice)
                else:
                    assert isinstance(node, ast.Subscript)
                    container = copy.deepcopy(node.value)
                    node.slice = ast.Call(ast.Name(ALIAS, ast.Load()), [container, node.slice], [])
            shown = _src(sites[0][0])
            return shown if len(sites) == 1 else f"{shown}  # and {len(sites) - 1} more"

        return apply

    @staticmethod
    def _aliasable_key(arg: ast.expr) -> bool:
        if isinstance(arg, ast.JoinedStr):
            return any(isinstance(v, ast.FormattedValue) for v in arg.values)
        if isinstance(arg, ast.Tuple):
            return any(isinstance(e, ast.Name | ast.JoinedStr) for e in arg.elts)
        return False

    @staticmethod
    def _constant(arg: ast.expr) -> ast.expr:
        if isinstance(arg, ast.JoinedStr):
            text = "".join(
                v.value
                for v in arg.values
                if isinstance(v, ast.Constant) and isinstance(v.value, str)
            )
            return ast.Constant(text or "shared")
        if isinstance(arg, ast.Tuple):
            return ast.Tuple(
                [
                    ast.Constant("shared") if isinstance(e, ast.Name | ast.JoinedStr) else e
                    for e in arg.elts
                ],
                ast.Load(),
            )
        return arg

    @staticmethod
    def _instances(block: list[ast.stmt], ctx: Ctx) -> list[Edit]:
        """Zero-argument constructor calls ``f()`` made two or more times in one function
        (not awaited): build the object once and share it."""
        calls: dict[str, list[ast.Call]] = {}
        awaited: set[int] = set()
        for node in _walk_stmts(block):
            if isinstance(node, ast.Await):
                awaited.add(id(node.value))
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and not node.args
                and not node.keywords
            ):
                calls.setdefault(node.func.id, []).append(node)
        out: list[Edit] = []
        for name, nodes in calls.items():
            nodes = [n for n in nodes if id(n) not in awaited]
            if len(nodes) < 2 or name.startswith("_tf_mut"):
                continue

            def apply(name: str = name) -> str:
                first = next(
                    i
                    for i, s in enumerate(block)
                    if any(
                        isinstance(n, ast.Call)
                        and isinstance(n.func, ast.Name)
                        and n.func.id == name
                        and not n.args
                        for n in _walk_local(s)
                    )
                )
                for s in block[first:]:
                    for parent in _walk_local(s):
                        for fname, value in ast.iter_fields(parent):
                            if (
                                isinstance(value, ast.Call)
                                and isinstance(value.func, ast.Name)
                                and value.func.id == name
                                and not value.args
                            ):
                                setattr(parent, fname, ast.Name(SHARED, ast.Load()))
                            elif isinstance(value, list):
                                for k, item in enumerate(value):
                                    if (
                                        isinstance(item, ast.Call)
                                        and isinstance(item.func, ast.Name)
                                        and item.func.id == name
                                        and not item.args
                                    ):
                                        value[k] = ast.Name(SHARED, ast.Load())
                init = ast.Assign(
                    [ast.Name(SHARED, ast.Store())],
                    ast.Call(ast.Name(name, ast.Load()), [], []),
                )
                block.insert(first, init)
                return f"{_src(init)}  # and every later {name}() -> {SHARED}"

            out.append(Edit(nodes[0], ctx.qualname, apply))
        return out


def _awaited_call(stmt: ast.stmt) -> tuple[ast.Call, ast.Name | None] | None:
    """``await f(...)`` or ``x = await f(...)`` (not a gate): the call and the target."""
    target: ast.Name | None = None
    value: ast.expr | None = None
    if isinstance(stmt, ast.Expr):
        value = stmt.value
    elif (
        isinstance(stmt, ast.Assign)
        and len(stmt.targets) == 1
        and isinstance(stmt.targets[0], ast.Name)
    ):
        value, target = stmt.value, stmt.targets[0]
    if (
        isinstance(value, ast.Await)
        and isinstance(value.value, ast.Call)
        and _call_name(value.value) not in GATE_CALLS
    ):
        return value.value, target
    return None


def _gather(calls: list[ast.expr]) -> ast.Await:
    func = ast.Attribute(ast.Name(ASYNCIO, ast.Load()), "gather", ast.Load())
    return ast.Await(ast.Call(func, calls, []))


class Parallelize(Operator):
    name = "Parallelize"
    description = "turn two sequential awaits, or a loop of awaits, into `asyncio.gather`"

    def edits(self, blocks: Sequence[Block]) -> list[Edit]:
        out: list[Edit] = []
        for block, ctx, _after in blocks:
            if not ctx.is_async:
                continue
            for i, stmt in enumerate(block):
                first = _awaited_call(stmt)
                if i + 1 < len(block):
                    second = _awaited_call(block[i + 1])
                    if first and second and not self._depends(first[1], second[0]):
                        out.append(Edit(stmt, ctx.qualname, self._pair(block, i)))
                if (
                    isinstance(stmt, ast.For)
                    and not stmt.orelse
                    and len(stmt.body) == 1
                    and isinstance(stmt.body[0], ast.Expr)
                    and _awaited_call(stmt.body[0])
                ):
                    out.append(Edit(stmt, ctx.qualname, self._loop(block, stmt)))
        return out

    @staticmethod
    def _depends(target: ast.Name | None, call: ast.Call) -> bool:
        if target is None:
            return False
        return any(isinstance(n, ast.Name) and n.id == target.id for n in ast.walk(call))

    @staticmethod
    def _pair(block: list[ast.stmt], i: int) -> Callable[[], str]:
        def apply() -> str:
            a, b = _awaited_call(block[i]), _awaited_call(block[i + 1])
            assert a is not None
            assert b is not None
            gathered = _gather([a[0], b[0]])
            new: ast.stmt
            if a[1] is None and b[1] is None:
                new = ast.Expr(gathered)
            else:
                targets = [t if t is not None else ast.Name("_", ast.Store()) for t in (a[1], b[1])]
                new = ast.Assign([ast.Tuple(list(targets), ast.Store())], gathered)
            block[i : i + 2] = [new]
            return _src(new)

        return apply

    @staticmethod
    def _loop(block: list[ast.stmt], stmt: ast.For) -> Callable[[], str]:
        def apply() -> str:
            body = stmt.body[0]
            assert isinstance(body, ast.Expr)
            assert isinstance(body.value, ast.Await)
            comp = ast.ListComp(
                body.value.value, [ast.comprehension(stmt.target, stmt.iter, [], 0)]
            )
            new = ast.Expr(_gather([ast.Starred(comp, ast.Load())]))
            return _splice(block, block.index(stmt), [new])

        return apply


def _early_exit(stmts: list[ast.stmt]) -> bool:
    """``return`` (of nothing or a constant), ``continue``, ``break`` or ``pass`` only."""
    return all(
        isinstance(s, ast.Continue | ast.Break | ast.Pass)
        or (isinstance(s, ast.Return) and (s.value is None or isinstance(s.value, ast.Constant)))
        for s in stmts
    )


def _membership(test: ast.expr) -> bool:
    return any(
        isinstance(n, ast.Compare) and any(isinstance(o, ast.In | ast.NotIn) for o in n.ops)
        for n in ast.walk(test)
    )


class DropGuard(Operator):
    name = "DropGuard"
    description = (
        "drop an idempotency, dedup or re-check guard: `if <shared or membership "
        "test>: return` is removed, `if x not in seen: <act>` becomes `<act>`"
    )

    def edits(self, blocks: Sequence[Block]) -> list[Edit]:
        out: list[Edit] = []
        for block, ctx, _after in blocks:
            for stmt in block:
                if not isinstance(stmt, ast.If) or stmt.orelse:
                    continue
                exits = _early_exit(stmt.body)
                checks = _membership(stmt.test) or ctx.reads(stmt.test)
                if exits and checks:
                    out.append(Edit(stmt, ctx.qualname, self._drop(block, stmt)))
                elif not exits and _membership(stmt.test) and any(ctx.writes(s) for s in stmt.body):
                    out.append(Edit(stmt, ctx.qualname, self._unguard(block, stmt)))
        return out

    @staticmethod
    def _drop(block: list[ast.stmt], stmt: ast.If) -> Callable[[], str]:
        return lambda: _splice(block, block.index(stmt), [])

    @staticmethod
    def _unguard(block: list[ast.stmt], stmt: ast.If) -> Callable[[], str]:
        return lambda: _splice(block, block.index(stmt), stmt.body)


@dataclass
class _Kinds:
    effect: bool = False
    persist: bool = False
    signal: bool = False


def _classify(stmt: ast.stmt, ctx: Ctx) -> _Kinds:
    kinds = _Kinds()
    for node in _walk_local(stmt):
        if isinstance(node, ast.Call):
            name = _call_name(node).lower()
            text = _src(node.func).lower()
            if any(w in name for w in PERSIST_WORDS) or "persist_write" in _src(node).lower():
                kinds.persist = True
            elif name == "add" and isinstance(node.func, ast.Attribute):
                kinds.persist = True  # records.add(...): bookkeeping of what is done
            elif name == "set" and not node.args:
                kinds.signal = True  # an Event
            elif name in ("send_message", "yield_output", "release", "notify"):
                kinds.signal = True
            elif name in ("set", "set_state", "aput", "put") and node.args:
                key = node.args[0]
                words = " ".join(
                    str(n.value).lower()
                    for n in ast.walk(key)
                    if isinstance(n, ast.Constant) and isinstance(n.value, str)
                )
                if any(w in words for w in SIGNAL_WORDS):
                    kinds.signal = True
                else:
                    kinds.effect = True
            elif name in WRITE_ATTRS or any(w in text for w in EFFECT_WORDS):
                kinds.effect = True
        elif ctx.writes(node) and isinstance(node, ast.Subscript | ast.Attribute):
            kinds.effect = True
    return kinds


def _names(stmts: Iterable[ast.stmt], ctx_type: type[ast.expr_context]) -> set[str]:
    return {
        n.id
        for n in _walk_stmts(list(stmts))
        if isinstance(n, ast.Name) and isinstance(n.ctx, ctx_type)
    }


class ReorderCommitPersist(Operator):
    name = "ReorderCommitPersist"
    description = (
        "move an effect (tool commit, result write) after the persist or done-signal "
        "statements that follow it"
    )

    def edits(self, blocks: Sequence[Block]) -> list[Edit]:
        out: list[Edit] = []
        for block, ctx, _after in blocks:
            kinds = [_classify(s, ctx) for s in block]
            for i, stmt in enumerate(block):
                if not kinds[i].effect or kinds[i].persist or kinds[i].signal:
                    continue
                if isinstance(stmt, ast.Return):
                    continue
                j = i + 1
                while j < len(block) and (kinds[j].persist or kinds[j].signal):
                    if kinds[j].effect or isinstance(block[j], ast.Return):
                        break
                    j += 1
                if j == i + 1:
                    continue
                run = block[i + 1 : j]
                if _names([stmt], ast.Store) & _names(run, ast.Load) or _names(
                    run, ast.Store
                ) & _names([stmt], ast.Load):
                    continue
                out.append(Edit(stmt, ctx.qualname, self._move(block, stmt, len(run))))
        return out

    @staticmethod
    def _move(block: list[ast.stmt], stmt: ast.stmt, past: int) -> Callable[[], str]:
        def apply() -> str:
            i = block.index(stmt)
            run = block[i + 1 : i + 1 + past]
            block[i : i + 1 + past] = [*run, stmt]
            return "\n".join(_src(s) for s in [*run, stmt])

        return apply


class DropShield(Operator):
    name = "DropShield"
    description = "drop cancellation protection: `asyncio.shield(x)` -> `x`, `shield=True` -> off"

    def edits(self, blocks: Sequence[Block]) -> list[Edit]:
        out: list[Edit] = []
        for block, ctx, _after in blocks:
            for stmt in block:
                for node in _walk_local(stmt):
                    for fname, value in ast.iter_fields(node):
                        if (
                            isinstance(value, ast.Call)
                            and _call_name(value) == "shield"
                            and len(value.args) == 1
                        ):
                            out.append(Edit(value, ctx.qualname, self._unwrap(node, fname, value)))
                    if isinstance(node, ast.Call):
                        for kw in node.keywords:
                            if (
                                kw.arg == "shield"
                                and _call_name(node) in SCOPES
                                and isinstance(kw.value, ast.Constant)
                                and kw.value.value is True
                            ):
                                out.append(Edit(node, ctx.qualname, self._off(node, kw)))
            # statements are revisited once per enclosing block: keep only this block's
            # direct statements' nodes once
        unique: dict[int, Edit] = {}
        for e in out:
            unique.setdefault(id(e.node), e)
        return list(unique.values())

    @staticmethod
    def _unwrap(parent: ast.AST, fname: str, call: ast.Call) -> Callable[[], str]:
        def apply() -> str:
            setattr(parent, fname, call.args[0])
            return _src(call.args[0])

        return apply

    @staticmethod
    def _off(call: ast.Call, kw: ast.keyword) -> Callable[[], str]:
        def apply() -> str:
            kw.value = ast.Constant(False)
            return _src(call)

        return apply


class DropReducer(Operator):
    name = "DropReducer"
    description = "drop a state-channel reducer: `Annotated[T, reducer]` -> `T`"

    def edits(self, blocks: Sequence[Block]) -> list[Edit]:
        out: list[Edit] = []
        seen: set[int] = set()
        for block, ctx, _after in blocks:
            for stmt in block:
                for node in _walk_local(stmt):
                    for fname, value in ast.iter_fields(node):
                        if (
                            isinstance(value, ast.Subscript)
                            and id(value) not in seen
                            and _src(value.value).endswith("Annotated")
                            and isinstance(value.slice, ast.Tuple)
                            and len(value.slice.elts) >= 2
                        ):
                            seen.add(id(value))
                            out.append(Edit(value, ctx.qualname, self._fn(node, fname, value)))
        return out

    @staticmethod
    def _fn(parent: ast.AST, fname: str, value: ast.Subscript) -> Callable[[], str]:
        def apply() -> str:
            assert isinstance(value.slice, ast.Tuple)
            setattr(parent, fname, value.slice.elts[0])
            return _src(value.slice.elts[0])

        return apply


OPERATORS: tuple[Operator, ...] = (
    RemoveLock(),
    RemoveLockAndTxn(),
    SplitRMW(),
    AliasState(),
    Parallelize(),
    DropGuard(),
    ReorderCommitPersist(),
    DropShield(),
    DropReducer(),
    DropTransaction(),
)


def operator(name: str) -> Operator:
    for op in OPERATORS:
        if op.name == name:
            return op
    raise KeyError(name)


# ---------------------------------------------------------------------------
# Scope, mutants, loading


def _module_names(tree: ast.Module) -> frozenset[str]:
    names: set[str] = set()
    for stmt in tree.body:
        if isinstance(stmt, ast.Import | ast.ImportFrom):
            names.update((a.asname or a.name).split(".")[0] for a in stmt.names)
        elif isinstance(stmt, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            names.add(stmt.name)
        elif isinstance(stmt, ast.Assign | ast.AnnAssign):
            targets = stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]
            for t in targets:
                names.update(n.id for n in ast.walk(t) if isinstance(n, ast.Name))
    return frozenset(names)


def scope(tree: ast.Module, root: str) -> list[str]:
    """``root`` and the module-level functions it reaches by name, in source order."""
    defs = {s.name: s for s in tree.body if isinstance(s, ast.FunctionDef | ast.AsyncFunctionDef)}
    if root not in defs:
        raise KeyError(f"no module-level function {root!r}")
    reached = {root}
    todo = [root]
    while todo:
        fn = defs[todo.pop()]
        for node in ast.walk(fn):
            if isinstance(node, ast.Name) and node.id in defs and node.id not in reached:
                reached.add(node.id)
                todo.append(node.id)
    return [name for name in defs if name in reached]


def _edits(tree: ast.Module, functions: Sequence[str], op: Operator) -> list[Edit]:
    module_names = _module_names(tree)
    defs = {s.name: s for s in tree.body if isinstance(s, ast.FunctionDef | ast.AsyncFunctionDef)}
    blocks: list[Block] = []
    for name in functions:
        blocks.extend(_function_blocks(defs[name], name, module_names))
    return op.edits(blocks)


def _with_prelude(tree: ast.Module) -> ast.Module:
    prelude = ast.parse(PRELUDE).body
    at = 0
    for i, stmt in enumerate(tree.body):
        doc = i == 0 and isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant)
        future = isinstance(stmt, ast.ImportFrom) and stmt.module == "__future__"
        if doc or future:
            at = i + 1
        else:
            break
    tree.body[at:at] = prelude
    return tree


@dataclass(frozen=True)
class Site:
    operator: str
    function: str  # qualified name inside the module
    lineno: int
    col: int
    before: str
    after: str

    def describe(self) -> str:
        return f"{self.operator} in {self.function} (line {self.lineno})"


_counter = itertools.count()


@dataclass
class Mutant:
    """One mutation of ``module``; ``target`` is the function to run."""

    id: str
    module: str
    target: str
    site: Site
    source: str
    control: bool = False
    _loaded: types.ModuleType | None = field(default=None, repr=False, compare=False)

    @property
    def operator(self) -> str:
        return self.site.operator

    def load(self) -> Any:
        """Execute the mutant source as a fresh module; return its ``target``."""
        if self._loaded is None:
            self._loaded = load_module(self.source, self.module, tag=self.id)
        return getattr(self._loaded, self.target)

    def unload(self) -> None:
        if self._loaded is not None:
            sys.modules.pop(self._loaded.__name__, None)
            linecache.cache.pop(self._loaded.__file__ or "", None)
            self._loaded = None


def load_module(source: str, like: str, *, tag: str = "") -> types.ModuleType:
    """Execute ``source`` as a new module that sits in ``like``'s package (so relative
    imports work), under a fresh name registered in ``sys.modules``."""
    n = next(_counter)
    name = f"{like}__mutant{n}"
    filename = f"<mutant {tag or n} of {like}>"
    package = like.rpartition(".")[0]
    module = types.ModuleType(name)
    module.__file__ = filename
    module.__package__ = package
    linecache.cache[filename] = (len(source), None, source.splitlines(True), filename)
    sys.modules[name] = module
    try:
        exec(compile(source, filename, "exec"), module.__dict__)
    except BaseException:
        sys.modules.pop(name, None)
        linecache.cache.pop(filename, None)
        raise
    return module


def mutants(
    source: str,
    module: str,
    target: str,
    operators: Sequence[Operator] = OPERATORS,
    *,
    functions: Sequence[str] | None = None,
) -> list[Mutant]:
    """All single-edit mutants of ``source`` (the text of ``module``) inside ``target``
    and the module-level functions it reaches (or exactly ``functions``)."""
    tree = ast.parse(source)
    funcs = list(functions) if functions is not None else scope(tree, target)
    out: list[Mutant] = []
    short = target.removesuffix("_twin")
    for op in operators:
        count = len(_edits(tree, funcs, op))
        for k in range(count):
            fresh = ast.parse(source)
            edit = _edits(fresh, funcs, op)[k]
            node = edit.node
            before = _src(node)
            after = edit.apply()
            text = _src(_with_prelude(fresh))
            site = Site(
                op.name,
                edit.qualname,
                getattr(node, "lineno", 0),
                getattr(node, "col_offset", 0),
                before,
                after,
            )
            out.append(Mutant(f"{short}/{op.name}/{k}", module, target, site, text, op.control))
    return out
