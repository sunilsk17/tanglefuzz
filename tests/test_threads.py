from __future__ import annotations

import concurrent.futures
import queue
import threading
import time

import tanglefuzz as tf
from tanglefuzz.events import GateKind


def _inc(env: tf.Env, box: dict[str, int], lock: threading.Lock | None = None) -> None:
    ctl = env.controller
    if lock is not None:
        lock.acquire()
    try:
        value = box["n"]
        ctl.read("n", value)
        tf.gate_sync(GateKind.STATE_READ, "n")
        box["n"] = value + 1
        ctl.write("n", value + 1)
    finally:
        if lock is not None:
            lock.release()


def thread_lost_update(env: tf.Env) -> None:
    box = {"n": 0}
    threads = [threading.Thread(target=_inc, args=(env, box)) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    env.invariant(box["n"] == 2, f"n={box['n']}")


def thread_locked_update(env: tf.Env) -> None:
    box = {"n": 0}
    lock = threading.Lock()
    threads = [threading.Thread(target=_inc, args=(env, box, lock)) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    env.invariant(box["n"] == 3, f"n={box['n']}")


def executor_updates(env: tf.Env, workers: int) -> None:
    box = {"n": 0}
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(_inc, env, box) for _ in range(3)]
        done, _ = concurrent.futures.wait(futures)
        assert len(done) == 3
    env.invariant(box["n"] == 3, f"n={box['n']}")


def executor_racy(env: tf.Env) -> None:
    executor_updates(env, 4)


def executor_serial(env: tf.Env) -> None:
    executor_updates(env, 1)


def producer_consumer(env: tf.Env) -> None:
    q: queue.Queue[int] = queue.Queue(maxsize=1)
    got: list[int] = []

    def produce() -> None:
        for i in range(3):
            q.put(i)

    def consume() -> None:
        for _ in range(3):
            got.append(q.get())

    threads = [threading.Thread(target=produce), threading.Thread(target=consume)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    env.invariant(got == [0, 1, 2], f"got {got}")


def lock_order_deadlock(env: tf.Env) -> None:
    a, b = threading.Lock(), threading.Lock()

    def one(first: threading.Lock, second: threading.Lock) -> None:
        with first:
            tf.gate_sync(GateKind.ROUTE, "between")
            with second:
                pass

    threads = [threading.Thread(target=one, args=(a, b)), threading.Thread(target=one, args=(b, a))]
    for t in threads:
        t.start()
    for t in threads:
        t.join()


def sleepers(env: tf.Env) -> None:
    order: list[str] = []

    def nap(name: str, seconds: float) -> None:
        time.sleep(seconds)
        order.append(name)

    threads = [threading.Thread(target=nap, args=(n, s)) for n, s in (("slow", 300), ("fast", 60))]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    env.invariant(order == ["fast", "slow"], f"order {order}")
    env.invariant(time.time() - 1_800_000_000.0 == 300, f"clock {time.time()}")


def uncontrolled_block(env: tf.Env) -> None:
    queue.SimpleQueue().get()  # C-level blocking: outside control


def test_thread_race_found_and_lock_fixes_it() -> None:
    report = tf.explore(thread_lost_update, strategy="random", schedules=30)
    assert not report.ok
    assert {"G-single", "invariant"} <= {v.kind for v in report.failures[0].violations}
    assert report.failures[0].deterministic is True
    for strategy in ("random", "pos", "pct"):
        assert tf.explore(thread_locked_update, strategy=strategy, schedules=30).ok


def test_executor_threads_are_controlled() -> None:
    assert not tf.explore(executor_racy, strategy="pos", schedules=30).ok
    assert tf.explore(executor_serial, strategy="pos", schedules=30).ok


def test_condition_based_queue() -> None:
    for strategy in ("fifo", "random", "pct"):
        report = tf.explore(producer_consumer, strategy=strategy, schedules=20)
        assert report.ok, report.summary()


def test_lock_order_deadlock() -> None:
    report = tf.explore(lock_order_deadlock, strategy="random", schedules=30)
    assert "deadlock" in {v.kind for f in report.failures for v in f.violations}
    assert report.failures[0].deterministic is True


def test_virtual_sleep() -> None:
    start = time.monotonic()
    report = tf.explore(sleepers, strategy="random", schedules=5)
    assert report.ok, report.summary()
    assert time.monotonic() - start < 5


def test_block_outside_control_is_reported() -> None:
    result = tf.run_schedule(
        uncontrolled_block, tf.make_strategy("fifo"), seed=0, block_timeout=0.3
    )
    assert [v.kind for v in result.violations] == ["blockedoutsidecontrol"]
    assert "SimpleQueue" in result.violations[0].message or "get" in result.violations[0].message


def test_patches_are_restored() -> None:
    lock_type, start = threading.Lock, threading.Thread.start
    tf.explore(thread_lost_update, strategy="random", schedules=3)
    assert threading.Lock is lock_type
    assert threading.Thread.start is start
    assert tf.current() is None


def asyncio_inside_threads(env: tf.Env) -> None:
    """An event loop in a controlled thread, with to_thread workers racing."""
    import asyncio

    box = {"n": 0}

    async def main() -> None:
        await asyncio.gather(*(asyncio.to_thread(_inc, env, box) for _ in range(2)))
        await asyncio.sleep(30)  # virtual

    asyncio.run(main())
    env.invariant(box["n"] == 2, f"n={box['n']}")


def test_event_loop_inside_thread_mode() -> None:
    start = time.monotonic()
    report = tf.explore(asyncio_inside_threads, strategy="random", schedules=30, stop_after=None)
    assert time.monotonic() - start < 20
    assert 0 < len(report.failures) < 30, report.summary()
    assert report.failures[0].deterministic is True
    assert {v.kind for v in report.failures[0].violations} >= {"G-single", "invariant"}


def test_join_current_thread_raises_like_threading() -> None:
    def program(env: tf.Env) -> None:
        errors: list[str] = []

        def body() -> None:
            try:
                threading.current_thread().join()
            except RuntimeError as exc:
                errors.append(str(exc))

        t = threading.Thread(target=body)
        t.start()
        t.join()
        env.invariant(errors == ["cannot join current thread"], f"got {errors}")

    result = tf.run_schedule(program, tf.Fifo(), seed=0, block_timeout=2)
    assert result.violations == []


def test_executor_shutdown_cancel_futures_cancels_queued_work() -> None:
    def program(env: tf.Env) -> None:
        ran: list[int] = []
        pool = concurrent.futures.ThreadPoolExecutor(max_workers=1)
        futures = [pool.submit(ran.append, i) for i in range(3)]
        pool.shutdown(wait=True, cancel_futures=True)
        env.invariant(len(ran) <= 1, f"queued work ran after cancel_futures: {ran}")
        env.invariant(
            all(f.cancelled() for f in futures[len(ran) :]), "queued futures not cancelled"
        )

    result = tf.run_schedule(program, tf.Fifo(), seed=0)
    assert result.violations == []
