"""The controller: runs one schedule of a program with every gated step under control.

A controlled task that reaches a gate parks on a future. The driver waits until the
event loop has nothing runnable left (quiescence), asks the strategy which parked event
goes next, and releases exactly that one. Time is virtual: timers fire only when nothing
else can run, and the clock jumps straight to them.
"""

from __future__ import annotations

import asyncio
import contextlib
import random
import time
import uuid
import weakref
from collections.abc import Callable, Coroutine, Iterable, Iterator
from contextvars import ContextVar
from typing import Any, Protocol

from tanglefuzz.events import Event, GateKind, History, OpType
from tanglefuzz.strategies import Strategy

_current: ContextVar[ControllerBase | None] = ContextVar("tanglefuzz_controller", default=None)
_txn: ContextVar[str | None] = ContextVar("tanglefuzz_txn", default=None)
_session: ContextVar[str | None] = ContextVar("tanglefuzz_session", default=None)
_tenant: ContextVar[str | None] = ContextVar("tanglefuzz_tenant", default=None)

_EPOCH = 1_800_000_000.0  # fixed wall-clock origin for virtual time.time()


class ControlError(Exception):
    """Base class for problems detected while driving a schedule."""


class Deadlock(ControlError):
    """The main task is not done, but nothing can run, no gate is parked and no timer
    is pending."""


class StepLimitExceeded(ControlError):
    """The schedule took more scheduling decisions than allowed, or a task spun without
    ever parking (a livelock)."""


class ScheduleDiverged(ControlError):
    """Replay asked for an event that does not exist in this run: the program is not
    deterministic under the controlled schedule."""


class Clock(Protocol):
    def time(self) -> float: ...


# set by thread mode (tanglefuzz.threads) for the duration of a run; threads do not
# inherit context variables, so controlled threads find their controller here
_thread_controller: ControllerBase | None = None


def current() -> ControllerBase | None:
    """The controller of the schedule being run, or None outside tanglefuzz (and in
    threads tanglefuzz does not control)."""
    controller = _current.get()
    if controller is not None:
        return controller
    tc = _thread_controller
    if tc is not None and tc.controls_current_thread():
        return tc
    return None


# Gate kinds that only_gates() may switch off. Thread starts, blocking waits and crash
# points are infrastructure and always stay on.
OPTIONAL_GATES = frozenset(
    {
        GateKind.LLM_DELIVER,
        GateKind.TOOL_START,
        GateKind.TOOL_COMMIT,
        GateKind.STATE_READ,
        GateKind.STATE_WRITE,
        GateKind.PERSIST_WRITE,
        GateKind.ROUTE,
    }
)
_disabled_gates: frozenset[GateKind] = frozenset()


@contextlib.contextmanager
def only_gates(kinds: Iterable[GateKind | str]) -> Iterator[None]:
    """Make every optional gate kind not in ``kinds`` a no-op (not a scheduling point)
    while the block runs: the gate-granularity ablation. Recording is unaffected."""
    global _disabled_gates
    keep = {GateKind(k) for k in kinds}
    previous = _disabled_gates
    _disabled_gates = OPTIONAL_GATES - keep
    try:
        yield
    finally:
        _disabled_gates = previous


async def gate(kind: GateKind, key: str | None = None, **detail: Any) -> None:
    """Park the calling task until the controller releases it. A no-op outside a run,
    so instrumented code also works normally."""
    if kind in _disabled_gates:
        return
    controller = current()
    if controller is not None:
        await controller.gate(kind, key, **detail)


def gate_sync(kind: GateKind, key: str | None = None, **detail: Any) -> None:
    """The gate for synchronous code. In thread mode the calling thread parks until the
    controller picks this event; in asyncio mode (where sync code cannot park) and
    outside a run it is a no-op."""
    if kind in _disabled_gates:
        return
    controller = current()
    if controller is not None:
        controller.gate_sync(kind, key, **detail)


class TangleLoop(asyncio.SelectorEventLoop):
    """An event loop with virtual time, deterministic task names and an executor that
    runs submitted callables on the loop thread, one at a time, behind a gate."""

    def __init__(self) -> None:
        super().__init__()
        self._vnow = 0.0
        self._names: weakref.WeakKeyDictionary[asyncio.Task[Any], str] = weakref.WeakKeyDictionary()
        self._children: dict[str, int] = {}
        self.set_task_factory(self._make_task)  # type: ignore[arg-type]

    # virtual time ------------------------------------------------------------
    def time(self) -> float:
        return self._vnow

    def advance_to(self, when: float) -> None:
        self._vnow = max(self._vnow, when)

    def next_timer(self) -> float | None:
        live = [h.when() for h in self._scheduled if not h.cancelled()]  # type: ignore[attr-defined]
        return min(live) if live else None

    def has_ready(self) -> bool:
        return bool(self._ready)  # type: ignore[attr-defined]

    # task naming -------------------------------------------------------------
    def _make_task(
        self, loop: asyncio.AbstractEventLoop, coro: Coroutine[Any, Any, Any], **kwargs: Any
    ) -> asyncio.Task[Any]:
        parent = asyncio.current_task(self)
        parent_name = self._names.get(parent, "root") if parent is not None else "root"
        n = self._children.get(parent_name, 0) + 1
        self._children[parent_name] = n
        if parent_name == "root":
            name = "driver" if n == 1 else f"root.{n}"
        elif parent_name == "driver":
            name = "main" if n == 1 else f"driver.{n}"
        else:
            name = f"{parent_name}.{n}"
        task: asyncio.Task[Any] = asyncio.Task(coro, loop=loop, **kwargs)
        self._names[task] = name
        return task

    def task_name(self, task: asyncio.Task[Any] | None = None) -> str:
        if task is None:
            task = asyncio.current_task(self)
        if task is None:
            return "root"
        return self._names.get(task, task.get_name())

    def all_named(self) -> dict[str, asyncio.Task[Any]]:
        return {name: task for task, name in self._names.items()}

    # executor ----------------------------------------------------------------
    def run_in_executor(  # type: ignore[override]
        self, executor: Any, func: Callable[..., Any], *args: Any
    ) -> Any:
        """Run ``func`` on the loop thread behind a ``thread.run`` gate instead of on a
        real thread. ``asyncio.to_thread`` goes through here."""

        async def run_sync() -> Any:
            await gate(GateKind.THREAD, None, func=getattr(func, "__qualname__", repr(func)))
            return func(*args)

        return self.create_task(run_sync())


class ControllerBase:
    """Scheduling decisions and the recorded history of one schedule. The asyncio
    :class:`Controller` and the thread-mode controller share this recording API."""

    def __init__(self, strategy: Strategy, *, max_steps: int = 10_000) -> None:
        self.strategy = strategy
        self.max_steps = max_steps
        strategy.attach(self)
        self.history = History()
        self.trace: list[Event] = []
        self._next_event = 0
        self._next_write = 0
        self._versions: dict[str, str | None] = {}
        self.meta: dict[str, Any] = {}  # scratch space for adapters, per schedule

    async def gate(self, kind: GateKind, key: str | None = None, **detail: Any) -> None:
        raise NotImplementedError

    def gate_sync(self, kind: GateKind, key: str | None = None, **detail: Any) -> None:
        """Sync code cannot park on an asyncio controller: no scheduling point."""

    def controls_current_thread(self) -> bool:
        return False

    def time(self) -> float:
        raise NotImplementedError

    def _new_event(self, kind: GateKind, key: str | None, detail: dict[str, Any]) -> Event:
        event = Event(self._next_event, self.task_name(), kind, key, detail)
        self._next_event += 1
        return event

    def task_name(self) -> str:
        raise NotImplementedError

    # recording -------------------------------------------------------------
    def txn(self) -> str:
        return _txn.get() or self.task_name()

    def version(self, key: str) -> str | None:
        """The write id of the latest recorded write to ``key`` (None: initial value)."""
        return self._versions.get(key)

    def read(
        self,
        key: str,
        value: Any = None,
        *,
        version: str | object | None = ...,
        txn: str | None = None,
    ) -> None:
        """Record a read. ``version`` defaults to the latest write of ``key``; pass an
        explicit write id when the reader saw an older snapshot."""
        write_id = self._versions.get(key) if version is ... else version
        self.history.record(
            self.task_name(),
            OpType.OK,
            "read",
            key=key,
            value=value,
            write_id=write_id,  # type: ignore[arg-type]
            txn=txn or self.txn(),
            **_tags(),
        )

    def write(
        self,
        key: str,
        value: Any = None,
        *,
        txn: str | None = None,
        write_id: str | None = None,
    ) -> str:
        """Record a write (the installation of a new version of ``key``) and return its
        unique write id. Pass the id :meth:`write_issued` returned to install a write
        that was issued earlier, possibly by another task."""
        if write_id is None:
            self._next_write += 1
            write_id = f"w{self._next_write}"
        self._versions[key] = write_id
        self.history.record(
            self.task_name(),
            OpType.OK,
            "write",
            key=key,
            value=value,
            write_id=write_id,
            txn=txn or self.txn(),
            **_tags(),
        )
        return write_id

    def write_issued(self, key: str, value: Any = None, *, txn: str | None = None) -> str:
        """Record that the current session issued a write of ``key`` that is installed
        later (an asynchronous or replicated store), and return its write id. Install it
        with ``write(key, value, write_id=...)``. The session guarantees then use the
        issue point for session order and the install point for version order, which
        is what makes monotonic writes and writes-follow-reads checkable."""
        self._next_write += 1
        write_id = f"w{self._next_write}"
        self.history.record(
            self.task_name(),
            OpType.INVOKE,
            "write-issue",
            key=key,
            value=value,
            write_id=write_id,
            txn=txn or self.txn(),
            **_tags(),
        )
        return write_id

    def tool_start(self, call_id: str, name: str, **info: Any) -> None:
        self.history.record(
            self.task_name(),
            OpType.INVOKE,
            "tool",
            key=call_id,
            value={"name": name, **info},
            txn=self.txn(),
            **_tags(),
        )

    def tool_commit(self, call_id: str, name: str, ok: bool | None = True, **info: Any) -> None:
        """Record a tool call's outcome: ok, failed, or ``ok=None`` for indeterminate
        (cancelled mid-flight: the effect may or may not have happened)."""
        self.history.record(
            self.task_name(),
            OpType.INFO if ok is None else OpType.OK if ok else OpType.FAIL,
            "tool",
            key=call_id,
            value={"name": name, **info},
            txn=self.txn(),
            **_tags(),
        )

    def snapshot_taken(self) -> None:
        """Mark that persisted history was inspected, so the effect ledger applies even
        if it holds no tool calls at all. Adapters call it before ``persisted``."""
        self.history.record(self.task_name(), OpType.OK, "persist", key=None)

    def persisted(self, call_id: str, **info: Any) -> None:
        """Record that a tool call (and its result) is present in persisted history."""
        self.history.record(self.task_name(), OpType.OK, "persist", key=call_id, value=info or None)

    def abort(self, txn: str | None = None) -> None:
        """Mark a transaction as aborted: its writes must not be read (G1a)."""
        self.history.record(self.task_name(), OpType.FAIL, "txn", txn=txn or self.txn())

    # protocol oracles (checkers.PROTOCOL_CHECKS) --------------------------------
    def _protocol(self, type: OpType, f: str, key: str, **value: Any) -> None:
        self.history.record(
            self.task_name(), type, f, key=key, value=value, txn=self.txn(), **_tags()
        )

    def approval_requested(self, approval_id: str, call_id: str) -> None:
        """An approval prompt ``approval_id`` was shown to a human for tool call
        ``call_id``. From now on ``call_id`` may only run after an approve decision."""
        self._protocol(OpType.INVOKE, "approval", approval_id, call=call_id)

    def approval_resolved(self, approval_id: str, call_id: str, decision: str | bool) -> None:
        """The runtime applied the human's decision on ``approval_id`` to ``call_id``.
        ``decision`` is ``"approve"``/``True`` or ``"reject"``/``False``."""
        if isinstance(decision, bool):
            decision = "approve" if decision else "reject"
        if decision not in ("approve", "reject"):
            raise ValueError(f"decision must be 'approve' or 'reject', got {decision!r}")
        self._protocol(OpType.OK, "approval", approval_id, call=call_id, decision=decision)

    def budget_open(self, budget: str, initial: float) -> None:
        """Declare a shared numeric budget and its initial value."""
        self._protocol(OpType.INVOKE, "budget", budget, initial=initial)

    def debit(self, budget: str, amount: float) -> None:
        """Record that ``amount`` of ``budget`` was really consumed (negative: refund)."""
        self._protocol(OpType.OK, "budget", budget, debit=amount)

    def budget_balance(self, budget: str, value: float) -> None:
        """Record the balance the application stores for ``budget`` right now. The last
        such observation is the budget's final value."""
        self._protocol(OpType.INFO, "budget", budget, balance=value)

    def _rpc(self, type: OpType, request_id: str, event: str, conn: str | None) -> None:
        if conn is None:
            self._protocol(type, "rpc", request_id, event=event)
        else:
            self._protocol(type, "rpc", request_id, event=event, conn=conn)

    def request_sent(self, request_id: str, conn: str | None = None) -> None:
        """A JSON-RPC style request with this id was sent. ``conn`` scopes the id to one
        connection (client, transport, session): ids are matched as ``(conn, id)``, so
        two connections may reuse the same id. Pass the same ``conn`` to every helper
        for that request."""
        self._rpc(OpType.INVOKE, request_id, "request", conn)

    def response_received(self, request_id: str, conn: str | None = None) -> None:
        """A response for ``request_id`` was delivered to the caller."""
        self._rpc(OpType.OK, request_id, "response", conn)

    def cancel_sent(self, request_id: str, conn: str | None = None) -> None:
        """The caller asked to cancel ``request_id``."""
        self._rpc(OpType.INFO, request_id, "cancel", conn)

    def cancel_acked(self, request_id: str, conn: str | None = None) -> None:
        """The cancellation of ``request_id`` was acknowledged: it is final, no response
        for it may be delivered afterwards."""
        self._rpc(OpType.INFO, request_id, "cancel-ack", conn)

    def request_cancelled(self, request_id: str, conn: str | None = None) -> None:
        """The handler of ``request_id`` was actually aborted (the effect of a cancel)."""
        self._rpc(OpType.FAIL, request_id, "cancelled", conn)


class Controller(ControllerBase):
    """Drives an asyncio program: owns the scheduling decisions and the history of one
    schedule."""

    def __init__(
        self,
        strategy: Strategy,
        loop: TangleLoop,
        *,
        max_steps: int = 10_000,
        max_spins: int = 100_000,
    ) -> None:
        super().__init__(strategy, max_steps=max_steps)
        self.loop = loop
        self.max_spins = max_spins
        self._pending: dict[int, tuple[Event, asyncio.Future[None]]] = {}

    def task_name(self) -> str:
        return self.loop.task_name()

    def time(self) -> float:
        return self.loop.time()

    # gates -------------------------------------------------------------------
    async def gate(self, kind: GateKind, key: str | None = None, **detail: Any) -> None:
        event = self._new_event(kind, key, detail)
        future: asyncio.Future[None] = self.loop.create_future()
        self._pending[event.id] = (event, future)
        try:
            await future
        finally:
            # a task cancelled while parked (e.g. a sibling of a failed gather) must
            # not stay schedulable
            self._pending.pop(event.id, None)

    @property
    def pending(self) -> list[Event]:
        return [event for event, _ in self._pending.values()]

    async def _settle(self) -> None:
        spins = 0
        while self.loop.has_ready():
            spins += 1
            if spins > self.max_spins:
                raise StepLimitExceeded("a task keeps running without reaching a gate")
            await asyncio.sleep(0)

    async def drive(self, main: Coroutine[Any, Any, Any]) -> Any:
        main_task = self.loop.create_task(main)
        try:
            while True:
                await self._settle()
                if self._pending:
                    if len(self.trace) >= self.max_steps:
                        raise StepLimitExceeded(f"more than {self.max_steps} scheduling steps")
                    chosen = self.strategy.choose(self.pending)
                    event, future = self._pending.pop(chosen.id)
                    self.trace.append(event)
                    if not future.done():
                        future.set_result(None)
                    continue
                when = self.loop.next_timer()
                if when is not None:
                    self.loop.advance_to(when)
                    await asyncio.sleep(0)
                    continue
                break
            if not main_task.done():
                blocked = sorted(
                    name
                    for name, task in self.loop.all_named().items()
                    if not task.done() and name != "driver"
                )
                raise Deadlock("no task can make progress; blocked: " + ", ".join(blocked))
            return main_task.result()
        finally:
            await self._cancel_leftovers()

    async def _cancel_leftovers(self) -> None:
        me = asyncio.current_task(self.loop)
        leftovers = [t for t in asyncio.all_tasks(self.loop) if t is not me and not t.done()]
        for task in leftovers:
            task.cancel()
        for _ in range(100):
            if all(t.done() for t in leftovers):
                break
            await asyncio.sleep(0)


@contextlib.contextmanager
def transaction(label: str) -> Iterator[None]:
    """Group the recorded reads and writes inside the block into one transaction."""
    token = _txn.set(label)
    try:
        yield
    finally:
        _txn.reset(token)


@contextlib.contextmanager
def session(name: str) -> Iterator[None]:
    """Tag the ops recorded inside the block with session ``name``: the session
    guarantees (read-your-writes, monotonic reads, monotonic writes,
    writes-follow-reads) are checked per session. Threads started inside the block in
    thread mode inherit the tag."""
    token = _session.set(name)
    try:
        yield
    finally:
        _session.reset(token)


@contextlib.contextmanager
def tenant(name: str) -> Iterator[None]:
    """Tag the ops recorded inside the block with tenant ``name``: data written under
    one tenant must never be read under another. Threads started inside the block in
    thread mode inherit the tag."""
    token = _tenant.set(name)
    try:
        yield
    finally:
        _tenant.reset(token)


def _tags() -> dict[str, str | None]:
    return {"session": _session.get(), "tenant": _tenant.get()}


RuntimePatch = Callable[[random.Random, Clock], contextlib.AbstractContextManager[Any]]
_RUNTIME_PATCHES: list[RuntimePatch] = []


def register_runtime_patch(patch: RuntimePatch) -> RuntimePatch:
    """Adapters register extra sources of nondeterminism to pin during each schedule
    (e.g. a framework's own id generator). ``patch(rng, loop)`` returns a context
    manager that is active for the whole schedule."""
    if patch not in _RUNTIME_PATCHES:
        _RUNTIME_PATCHES.append(patch)
    return patch


@contextlib.contextmanager
def deterministic_runtime(seed: int, loop: Clock) -> Iterator[random.Random]:
    """Seed ``random``, make ``uuid.uuid4`` seeded and make ``time.time`` virtual for
    the duration of one schedule. Best effort: code that imported these names directly
    is not covered, which the double-replay check reports."""
    rng = random.Random(seed)
    state = random.getstate()
    random.seed(seed)
    real_uuid4, real_time, real_time_ns = uuid.uuid4, time.time, time.time_ns

    def fake_uuid4() -> uuid.UUID:
        return uuid.UUID(int=rng.getrandbits(128), version=4)

    def fake_time() -> float:
        return _EPOCH + loop.time()

    def fake_time_ns() -> int:
        return int((_EPOCH + loop.time()) * 1e9)

    uuid.uuid4 = fake_uuid4
    time.time = fake_time
    time.time_ns = fake_time_ns
    try:
        with contextlib.ExitStack() as stack:
            for patch in _RUNTIME_PATCHES:
                stack.enter_context(patch(rng, loop))
            yield rng
    finally:
        uuid.uuid4, time.time, time.time_ns = real_uuid4, real_time, real_time_ns
        random.setstate(state)


def bind(controller: ControllerBase) -> Any:
    return _current.set(controller)


def unbind(token: Any) -> None:
    _current.reset(token)
