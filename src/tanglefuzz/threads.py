"""Thread mode: controlled scheduling of synchronous, multi-threaded programs.

A program written as ``def program(env)`` (not ``async``) runs in thread mode. Its
threads run one at a time, CHESS-style: the thread holding the token runs until it
reaches a scheduling point, hands the token back, and the strategy picks who runs next.

Scheduling points are gates (``gate_sync`` and the adapters' sync hooks) and every place
a thread would block: a contended lock, ``Condition``/``Event``/``Future`` waits (they are
built on locks), ``Thread.join``, ``time.sleep``. For the duration of a run tanglefuzz
replaces ``threading.Lock``, ``RLock`` and the internal ``_allocate_lock``, so primitives
created during the run are controlled; ``Thread.start`` registers new threads, and
``ThreadPoolExecutor.submit`` runs each task on a new controlled thread (respecting
``max_workers`` and FIFO start order). A started thread inherits the starter's
``tf.session`` and ``tf.tenant`` tags (but not its transaction). Timeouts and sleeps
use virtual time. An event loop started in a controlled thread (``asyncio.run`` inside
sync code, as CrewAI does) parks in its selector and keeps virtual time, so
``to_thread`` workers are controlled too; its own tasks interleave in the loop's usual
order.

Not controlled: primitives created before the run, C-level blocking calls such as
``queue.SimpleQueue.get`` or socket reads, and threads started by uncontrolled threads.
A controlled thread that blocks in one of those is reported after ``block_timeout``
real seconds, with its stack, instead of hanging the run.
"""

from __future__ import annotations

import _thread
import concurrent.futures
import contextlib
import selectors
import sys
import threading
import time
import traceback
from collections.abc import Callable, Iterator
from typing import Any

from tanglefuzz import controller as _ctl
from tanglefuzz.controller import ControlError, ControllerBase, Deadlock, StepLimitExceeded
from tanglefuzz.events import Event, GateKind
from tanglefuzz.strategies import Strategy

_RealLock = _thread.allocate_lock
_real_sleep = time.sleep
_real_monotonic = time.monotonic
_real_selector = selectors.DefaultSelector
_real_start = threading.Thread.start
_real_join = threading.Thread.join
_real_submit = concurrent.futures.ThreadPoolExecutor.submit
_real_shutdown = concurrent.futures.ThreadPoolExecutor.shutdown


class BlockedOutsideControl(ControlError):
    """A controlled thread neither reached a scheduling point nor finished in time: it is
    blocked in a primitive tanglefuzz does not control, or spinning."""


class _Abandoned(BaseException):
    """Raised in a parked thread to unwind it when the schedule is over."""


class VirtualClock:
    def __init__(self) -> None:
        self.now = 0.0

    def time(self) -> float:
        return self.now

    def advance_to(self, when: float) -> None:
        self.now = max(self.now, when)


class _RealEvent:
    """A minimal uncontrolled event for ``Thread._started`` (the starting thread waits
    for it while the new thread is still outside control)."""

    def __init__(self) -> None:
        self._lock = _RealLock()
        self._lock.acquire()
        self._set = False

    def is_set(self) -> bool:
        return self._set

    def set(self) -> None:
        if not self._set:
            self._set = True
            self._lock.release()

    def wait(self, timeout: float | None = None) -> bool:
        if self._set:
            return True
        got = self._lock.acquire(True, -1 if timeout is None else timeout)
        if got:
            self._lock.release()
        return self._set

    def clear(self) -> None:  # pragma: no cover - not used by Thread
        if self._set:
            self._lock.acquire()
            self._set = False


class _TState:
    """Bookkeeping for one controlled thread."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.wake = _RealLock()
        self.wake.acquire()
        self.event: Event | None = None
        self.enabled: Callable[[], bool] | None = None
        self.deadline: float | None = None
        self.timed_out = False
        self.done = False
        self.abandon = False
        self.children = 0
        self.error: BaseException | None = None
        self.result: Any = None


class ThreadController(ControllerBase):
    """Runs a synchronous program with token passing between its threads."""

    def __init__(
        self, strategy: Strategy, *, max_steps: int = 10_000, block_timeout: float = 10.0
    ) -> None:
        super().__init__(strategy, max_steps=max_steps)
        self.clock = VirtualClock()
        self.block_timeout = block_timeout
        self._sched = _RealLock()
        self._sched.acquire()
        self._mutex = _RealLock()  # guards _threads against not-yet-controlled children
        self._threads: dict[int, _TState] = {}
        self._order: list[_TState] = []
        self._locks = 0
        self.thread_errors: list[tuple[str, BaseException]] = []  # uncaught, non-main

    # identity ----------------------------------------------------------------
    def _me(self) -> _TState | None:
        with self._mutex:
            return self._threads.get(_thread.get_ident())

    def controls_current_thread(self) -> bool:
        return self._me() is not None

    def task_name(self) -> str:
        ts = self._me()
        return ts.name if ts is not None else "root"

    def time(self) -> float:
        return self.clock.time()

    def lock_name(self) -> str:
        self._locks += 1
        return f"lock#{self._locks}"

    # parking -----------------------------------------------------------------
    def park(
        self,
        kind: GateKind,
        key: str | None,
        detail: dict[str, Any],
        *,
        enabled: Callable[[], bool] | None = None,
        deadline: float | None = None,
    ) -> bool:
        """Hand the token back and wait to be picked. ``enabled`` says when the event may
        be picked (None: always); a ``deadline`` (virtual time) lets it fire as timed out
        when nothing else can run. Returns True if it timed out."""
        ts = self._me()
        if ts is None:
            raise RuntimeError("park() called from a thread tanglefuzz does not control")
        if ts.abandon:
            raise _Abandoned
        ts.event = self._new_event(kind, key, detail)
        ts.enabled, ts.deadline, ts.timed_out = enabled, deadline, False
        self._sched.release()
        ts.wake.acquire()
        if ts.abandon:
            raise _Abandoned
        return ts.timed_out

    def gate_sync(self, kind: GateKind, key: str | None = None, **detail: Any) -> None:
        if self._me() is not None:
            self.park(kind, key, detail)

    async def gate(self, kind: GateKind, key: str | None = None, **detail: Any) -> None:
        # an event loop inside a controlled thread: the whole thread parks
        self.gate_sync(kind, key, **detail)

    def block_until(
        self, ready: Callable[[], bool], key: str, timeout: float | None = None, **detail: Any
    ) -> bool:
        """Block the calling controlled thread until ``ready()``; False on timeout."""
        if ready():
            return True
        deadline = None if timeout is None or timeout < 0 else self.clock.now + timeout
        return not self.park(GateKind.BLOCK, key, detail, enabled=ready, deadline=deadline)

    # threads -----------------------------------------------------------------
    def _child_name(self) -> str:
        parent = self._me()
        if parent is None:
            return "root"
        parent.children += 1
        return f"{parent.name}.{parent.children}"

    def _register(self, name: str) -> _TState:
        ts = _TState(name)
        ts.event = Event(self._next_event, name, GateKind.THREAD, None, {"start": name})
        self._next_event += 1
        self._order.append(ts)
        return ts

    def _attach(self, ts: _TState) -> None:
        with self._mutex:
            self._threads[_thread.get_ident()] = ts

    def _run_controlled(self, ts: _TState, body: Callable[[], Any]) -> None:
        """The body of a controlled OS thread."""
        self._attach(ts)
        ts.wake.acquire()  # wait for the start event to be picked
        try:
            if not ts.abandon:
                ts.result = body()
        except _Abandoned:
            pass
        except BaseException as exc:
            ts.error = exc
            if ts.name != "main":
                self.thread_errors.append((ts.name, exc))
        finally:
            ts.done = True
            with self._mutex:
                self._threads.pop(_thread.get_ident(), None)
            self._sched.release()

    def start_thread(self, thread: threading.Thread) -> None:
        name = self._child_name()
        ts = self._register(name)
        run = thread.run
        # The new thread inherits the starter's session and tenant tags (tf.session,
        # tf.tenant), not its transaction: each thread is its own transaction unless
        # the program names one inside it.
        session, tenant = _ctl._session.get(), _ctl._tenant.get()

        def body() -> Any:
            _ctl._session.set(session)
            _ctl._tenant.set(tenant)
            return run()

        thread.run = lambda: self._run_controlled(ts, body)  # type: ignore[method-assign]
        thread.daemon = True  # an uncontrolled block must not hang interpreter exit
        thread._started = _RealEvent()  # type: ignore[attr-defined]
        thread._tanglefuzz = ts  # type: ignore[attr-defined]
        _real_start(thread)

    # driving -----------------------------------------------------------------
    def _parked(self) -> list[_TState]:
        return [ts for ts in self._order if not ts.done and ts.event is not None]

    def _wait_for_token(self, running: _TState) -> None:
        if self._sched.acquire(True, self.block_timeout):
            return
        raise BlockedOutsideControl(
            f"thread {running.name} did not reach a scheduling point within "
            f"{self.block_timeout}s; it is blocked outside tanglefuzz control or spinning:\n"
            + _stack_of(running, self)
        )

    def _give(self, ts: _TState, *, timed_out: bool = False) -> None:
        assert ts.event is not None
        if not timed_out:  # a timeout is not a choice: replay reaches it on its own
            self.trace.append(ts.event)
        ts.event, ts.enabled, ts.deadline, ts.timed_out = None, None, None, timed_out
        ts.wake.release()
        self._wait_for_token(ts)

    def drive(self, main: Callable[[], Any]) -> Any:
        main_ts = self._register("main")
        thread = threading.Thread(
            target=lambda: self._run_controlled(main_ts, main), name="tanglefuzz-main", daemon=True
        )
        thread._started = _RealEvent()  # type: ignore[attr-defined]
        _real_start(thread)
        try:
            while True:
                parked = self._parked()
                enabled = [ts for ts in parked if ts.enabled is None or ts.enabled()]
                if enabled:
                    if len(self.trace) >= self.max_steps:
                        raise StepLimitExceeded(f"more than {self.max_steps} scheduling steps")
                    by_id = {ts.event.id: ts for ts in enabled if ts.event is not None}
                    chosen = self.strategy.choose([ts.event for ts in enabled if ts.event])
                    self._give(by_id[chosen.id])
                    continue
                timed = [ts for ts in parked if ts.deadline is not None]
                if timed:
                    first = min(timed, key=lambda t: (t.deadline, t.event.id if t.event else 0))
                    assert first.deadline is not None
                    self.clock.advance_to(first.deadline)
                    self._give(first, timed_out=True)
                    continue
                break
            if not main_ts.done:
                blocked = sorted(
                    f"{ts.name} at {ts.event.kind}:{ts.event.key}"
                    for ts in self._parked()
                    if ts.event is not None
                )
                stacks = "\n".join(f"--- {ts.name}\n{_stack_of(ts, self)}" for ts in self._parked())
                raise Deadlock(
                    "no thread can make progress; blocked: " + ", ".join(blocked) + "\n" + stacks
                )
            if main_ts.error is not None:
                raise main_ts.error
            return main_ts.result
        finally:
            self._abandon_all()

    def _abandon_all(self) -> None:
        """Unwind every thread still parked (in creation order) once the run is over."""
        for _ in range(10_000):
            parked = self._parked()
            if not parked:
                return
            ts = parked[0]
            ts.abandon = True
            ts.event = None
            ts.wake.release()
            if not self._sched.acquire(True, self.block_timeout):
                return  # stuck outside control; it is a daemon thread


def _stack_of(ts: _TState, ctl: ThreadController) -> str:
    with ctl._mutex:
        idents = [i for i, t in ctl._threads.items() if t is ts]
    frames = sys._current_frames()
    for ident in idents:
        if ident in frames:
            stack = traceback.format_stack(frames[ident])
            mine = [f for f in stack if "tanglefuzz/threads.py" not in f]
            return "".join(mine[-8:])
    return "(stack unavailable)"


def _active() -> ThreadController | None:
    tc = _ctl._thread_controller
    if isinstance(tc, ThreadController) and tc.controls_current_thread():
        return tc
    return None


# ---------------------------------------------------------------------------
# controlled primitives


class ControlledLock:
    """``threading.Lock`` for thread mode: a contended acquire is a scheduling point."""

    def __init__(self) -> None:
        self._inner = _RealLock()
        tc = _active()
        self._name = tc.lock_name() if tc is not None else "lock"

    def acquire(self, blocking: bool = True, timeout: float = -1) -> bool:
        if self._inner.acquire(False):
            return True
        if not blocking:
            return False
        tc = _active()
        if tc is None:
            return self._inner.acquire(True, timeout)
        if not tc.block_until(lambda: not self._inner.locked(), self._name, timeout):
            return False
        return self._inner.acquire(False)

    def release(self) -> None:
        self._inner.release()

    def locked(self) -> bool:
        return self._inner.locked()

    __enter__ = acquire

    def __exit__(self, *exc: object) -> None:
        self.release()

    def _at_fork_reinit(self) -> None:
        self._inner = _RealLock()


class ControlledRLock:
    """``threading.RLock`` for thread mode, with the hooks ``Condition`` uses."""

    def __init__(self) -> None:
        self._block = ControlledLock()
        self._owner: int | None = None
        self._count = 0

    def acquire(self, blocking: bool = True, timeout: float = -1) -> bool:
        me = _thread.get_ident()
        if self._owner == me:
            self._count += 1
            return True
        if not self._block.acquire(blocking, timeout):
            return False
        self._owner, self._count = me, 1
        return True

    def release(self) -> None:
        if self._owner != _thread.get_ident():
            raise RuntimeError("cannot release un-acquired lock")
        self._count -= 1
        if self._count == 0:
            self._owner = None
            self._block.release()

    __enter__ = acquire

    def __exit__(self, *exc: object) -> None:
        self.release()

    def _is_owned(self) -> bool:
        return self._owner == _thread.get_ident()

    def _release_save(self) -> tuple[int, int | None]:
        state = (self._count, self._owner)
        self._count, self._owner = 0, None
        self._block.release()
        return state

    def _acquire_restore(self, state: tuple[int, int | None]) -> None:
        self._block.acquire()
        self._count, self._owner = state

    def _at_fork_reinit(self) -> None:
        self._block._at_fork_reinit()
        self._owner, self._count = None, 0


def _rlock(*args: Any, **kwargs: Any) -> ControlledRLock:
    return ControlledRLock()


def _start(self: threading.Thread) -> None:
    tc = _active()
    if tc is None:
        _real_start(self)
    else:
        tc.start_thread(self)


def _join(self: threading.Thread, timeout: float | None = None) -> None:
    tc = _active()
    ts: _TState | None = getattr(self, "_tanglefuzz", None)
    if tc is None or ts is None:
        _real_join(self, timeout)
        return
    if self is threading.current_thread():
        raise RuntimeError("cannot join current thread")
    if tc.block_until(lambda: ts.done, f"join:{ts.name}", timeout):
        _real_join(self)  # the OS thread is finishing; nothing else runs meanwhile


def _sleep(seconds: float) -> None:
    tc = _active()
    if tc is None:
        _real_sleep(seconds)
    elif seconds <= 0:
        tc.park(GateKind.BLOCK, None, {"sleep": 0})
    else:
        tc.park(
            GateKind.BLOCK,
            None,
            {"sleep": seconds},
            enabled=lambda: False,
            deadline=tc.clock.now + seconds,
        )


def _submit(
    self: concurrent.futures.ThreadPoolExecutor, fn: Callable[..., Any], /, *args: Any, **kw: Any
) -> concurrent.futures.Future[Any]:
    tc = _active()
    if tc is None:
        return _real_submit(self, fn, *args, **kw)
    if self._shutdown:
        raise RuntimeError("cannot schedule new futures after shutdown")
    state = self.__dict__.setdefault(
        "_tanglefuzz", {"queue": [], "running": 0, "threads": [], "futures": []}
    )
    cap = self._max_workers
    future: concurrent.futures.Future[Any] = concurrent.futures.Future()
    ticket = object()
    state["queue"].append(ticket)
    state["futures"].append(future)

    def work() -> None:
        tc_ = _active()
        assert tc_ is not None
        try:
            tc_.block_until(
                lambda: state["queue"][0] is ticket and state["running"] < cap, "executor-slot"
            )
        except _Abandoned:
            state["queue"].remove(ticket)
            future.cancel()  # never started: nobody may wait on it forever
            raise
        state["queue"].pop(0)
        state["running"] += 1
        try:
            if not future.set_running_or_notify_cancel():
                return
            try:
                result = fn(*args, **kw)
            except _Abandoned:
                future.set_exception(RuntimeError("abandoned when the tanglefuzz run ended"))
                raise
            except BaseException as exc:
                future.set_exception(exc)
            else:
                future.set_result(result)
        finally:
            state["running"] -= 1

    thread = threading.Thread(target=work, daemon=True)
    state["threads"].append(thread)
    thread.start()
    return future


def _shutdown(
    self: concurrent.futures.ThreadPoolExecutor, wait: bool = True, *, cancel_futures: bool = False
) -> None:
    state = self.__dict__.get("_tanglefuzz")
    if cancel_futures and state is not None:
        for future in state["futures"]:
            future.cancel()  # only succeeds for work that has not started
    if wait and state is not None and _active() is not None:
        for thread in state["threads"]:
            thread.join()
    _real_shutdown(self, wait=wait, cancel_futures=cancel_futures)


def _monotonic() -> float:
    """Virtual for controlled threads (so an event loop running in one keeps virtual
    time), real for everyone else."""
    tc = _active()
    return tc.clock.now if tc is not None else _real_monotonic()


class ControlledSelector:
    """A selector for event loops created during a thread-mode run: a blocking
    ``select`` parks the loop's thread until an fd is ready (for example a worker
    thread's ``call_soon_threadsafe`` wrote the self-pipe) or the virtual timeout."""

    def __init__(self) -> None:
        self._inner = _real_selector()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def select(self, timeout: float | None = None) -> list[Any]:
        tc = _active()
        if tc is None:
            return list(self._inner.select(timeout))
        ready = self._inner.select(0)
        if ready or (timeout is not None and timeout <= 0):
            return list(ready)
        deadline = None if timeout is None else tc.clock.now + timeout
        tc.park(
            GateKind.BLOCK,
            "selector",
            {},
            enabled=lambda: bool(self._inner.select(0)),
            deadline=deadline,
        )
        return list(self._inner.select(0))

    def close(self) -> None:
        self._inner.close()


@contextlib.contextmanager
def controlled_threading(tc: ThreadController) -> Iterator[None]:
    """Install the controlled primitives for one thread-mode run."""
    if _ctl._thread_controller is not None:
        raise RuntimeError("thread-mode runs cannot nest")
    pool = concurrent.futures.ThreadPoolExecutor
    patches: list[tuple[Any, str, Any]] = [
        (threading, "Lock", ControlledLock),
        (threading, "RLock", _rlock),
        (threading, "_allocate_lock", ControlledLock),
        (threading.Thread, "start", _start),
        (threading.Thread, "join", _join),
        (pool, "submit", _submit),
        (pool, "shutdown", _shutdown),
        (time, "sleep", _sleep),
        (time, "monotonic", _monotonic),
        (selectors, "DefaultSelector", ControlledSelector),
    ]
    saved = [(obj, name, getattr(obj, name)) for obj, name, _ in patches]
    _ctl._thread_controller = tc
    for obj, name, new in patches:
        setattr(obj, name, new)
    try:
        yield
    finally:
        for obj, name, old in saved:
            setattr(obj, name, old)
        _ctl._thread_controller = None
