"""Framework-free agent programs: the anomaly patterns of docs/SCOPE.md section 8.

Each agent step is an "LLM call" (an ``llm.deliver`` gate) between reads and writes of
shared state, which is how real agents hold a snapshot for seconds. Every bug program
has a ``*_twin`` that fixes it the way an application would.
"""

from __future__ import annotations

import asyncio
import contextlib

import tanglefuzz as tf
from tanglefuzz.events import GateKind


async def _think() -> None:
    await tf.gate(GateKind.LLM_DELIVER)


# 1. lost update -------------------------------------------------------------------


async def lost_update(env: tf.Env) -> None:
    """Two agents add an item to a shared cart count."""
    state = env.state("cart", {"items": 0})

    async def agent(name: str) -> None:
        with tf.transaction(name):
            items = await state.get("items")
            await _think()
            await state.set("items", items + 1)

    await asyncio.gather(agent("a"), agent("b"))
    env.invariant(state.snapshot()["items"] == 2, f"items={state.snapshot()['items']}")


async def lost_update_twin(env: tf.Env) -> None:
    state = env.state("cart", {"items": 0})
    lock = asyncio.Lock()

    async def agent(name: str) -> None:
        async with lock:
            with tf.transaction(name):
                items = await state.get("items")
                await _think()
                await state.set("items", items + 1)

    await asyncio.gather(agent("a"), agent("b"))
    env.invariant(state.snapshot()["items"] == 2, f"items={state.snapshot()['items']}")


# 2. read skew -------------------------------------------------------------------


async def read_skew(env: tf.Env) -> None:
    """A reporting agent reads two balances at different times while a transfer agent
    moves money between them: it sees a total that never existed."""
    state = env.state("acct", {"checking": 70, "savings": 30})
    seen: list[int] = []

    async def transfer() -> None:
        with tf.transaction("transfer"):
            checking = await state.get("checking")
            savings = await state.get("savings")
            await state.set("checking", checking - 20)
            await state.set("savings", savings + 20)

    async def report() -> None:
        with tf.transaction("report"):
            checking = await state.get("checking")
            await _think()
            savings = await state.get("savings")
            seen.append(checking + savings)

    await asyncio.gather(transfer(), report())
    env.invariant(seen == [100], f"report saw total {seen[0]}")


async def read_skew_twin(env: tf.Env) -> None:
    state = env.state("acct", {"checking": 70, "savings": 30})
    lock = asyncio.Lock()
    seen: list[int] = []

    async def transfer() -> None:
        async with lock:
            with tf.transaction("transfer"):
                checking = await state.get("checking")
                savings = await state.get("savings")
                await state.set("checking", checking - 20)
                await state.set("savings", savings + 20)

    async def report() -> None:
        async with lock:
            with tf.transaction("report"):
                checking = await state.get("checking")
                await _think()
                savings = await state.get("savings")
                seen.append(checking + savings)

    await asyncio.gather(transfer(), report())
    env.invariant(seen == [100], f"report saw total {seen[0]}")


# 3. write skew ------------------------------------------------------------------


async def write_skew(env: tf.Env) -> None:
    """Two on-call agents each go off call if the other is still on call."""
    state = env.state("oncall", {"alice": True, "bob": True})

    async def agent(me: str, other: str) -> None:
        with tf.transaction(me):
            if await state.get(other) and await state.get(me):
                await _think()
                await state.set(me, False)

    await asyncio.gather(agent("alice", "bob"), agent("bob", "alice"))
    snap = state.snapshot()
    env.invariant(snap["alice"] or snap["bob"], f"nobody on call: {snap}")


async def write_skew_twin(env: tf.Env) -> None:
    state = env.state("oncall", {"alice": True, "bob": True})
    lock = asyncio.Lock()

    async def agent(me: str, other: str) -> None:
        async with lock:
            with tf.transaction(me):
                if await state.get(other) and await state.get(me):
                    await _think()
                    await state.set(me, False)

    await asyncio.gather(agent("alice", "bob"), agent("bob", "alice"))
    snap = state.snapshot()
    env.invariant(snap["alice"] or snap["bob"], f"nobody on call: {snap}")


# 4. tool-effect reordering ------------------------------------------------------


async def _tool(env: tf.Env, call_id: str, name: str, index: int, effects: list[str]) -> None:
    ctl = env.controller
    ctl.tool_start(call_id, name, batch="resp_1", index=index)
    await tf.gate(GateKind.TOOL_START, f"tool:{name}", call_id=call_id)
    effects.append(name)
    ctl.tool_commit(call_id, name, batch="resp_1", index=index)


async def refund_before_cancel(env: tf.Env) -> None:
    """The model asks for ``cancel_order`` then ``refund`` in one response; the runtime
    runs them concurrently, so the refund can land on an order that is still open."""
    effects: list[str] = []
    calls = [("call_0", "cancel_order"), ("call_1", "refund")]
    await asyncio.gather(
        *(_tool(env, cid, name, i, effects) for i, (cid, name) in enumerate(calls))
    )
    env.invariant(effects == ["cancel_order", "refund"], f"effects ran as {effects}")


async def refund_before_cancel_twin(env: tf.Env) -> None:
    effects: list[str] = []
    calls = [("call_0", "cancel_order"), ("call_1", "refund")]
    for i, (cid, name) in enumerate(calls):
        await _tool(env, cid, name, i, effects)
    env.invariant(effects == ["cancel_order", "refund"], f"effects ran as {effects}")


# 5. double execution on retry ------------------------------------------------------


async def _charge(env: tf.Env, ledger: list[str], seen: set[str] | None) -> str:
    """A payment tool whose effect lands after 1 s and whose reply takes 4 s more."""
    ctl = env.controller
    if seen is not None and "pay-1" in seen:
        return "already charged"
    ctl.tool_start("pay-1", "charge")
    await asyncio.sleep(1)
    ledger.append("charge")
    if seen is not None:
        seen.add("pay-1")
    ctl.tool_commit("pay-1", "charge")
    await asyncio.sleep(4)
    return "charged"


async def _retrying_agent(env: tf.Env, seen: set[str] | None) -> list[str]:
    ledger: list[str] = []
    for _ in range(2):
        try:
            await asyncio.wait_for(_charge(env, ledger, seen), timeout=3)
            break
        except TimeoutError:
            await _think()  # the model decides to retry
    env.controller.snapshot_taken()
    env.controller.persisted("pay-1")
    return ledger


async def retry_double_charge(env: tf.Env) -> None:
    """A tool call times out after its effect happened; the agent retries it."""
    ledger = await _retrying_agent(env, None)
    env.invariant(ledger == ["charge"], f"charged {len(ledger)} times")


async def retry_double_charge_twin(env: tf.Env) -> None:
    """Same, with an idempotency key."""
    ledger = await _retrying_agent(env, set())
    env.invariant(ledger == ["charge"], f"charged {len(ledger)} times")


# 6. handoff race ----------------------------------------------------------------


async def handoff_race(env: tf.Env) -> None:
    """Two triage agents see the same unassigned ticket; both take it."""
    state = env.state("ticket", {"owner": None})
    worked: list[str] = []

    async def agent(name: str) -> None:
        with tf.transaction(name):
            if await state.get("owner") is None:
                await _think()
                await state.set("owner", name)
                worked.append(name)

    await asyncio.gather(agent("triage-a"), agent("triage-b"))
    env.invariant(len(worked) == 1, f"ticket worked by {worked}")


async def handoff_race_twin(env: tf.Env) -> None:
    """Same, claiming before thinking, atomically (no await between check and set)."""
    state = env.state("ticket", {"owner": None})
    worked: list[str] = []
    lock = asyncio.Lock()

    async def agent(name: str) -> None:
        async with lock:
            with tf.transaction(name):
                mine = await state.get("owner") is None
                if mine:
                    await state.set("owner", name)
        if mine:
            await _think()
            worked.append(name)

    await asyncio.gather(agent("triage-a"), agent("triage-b"))
    env.invariant(len(worked) == 1, f"ticket worked by {worked}")


# 7. resume duplication ------------------------------------------------------------


async def _step_with_crash(env: tf.Env, *, persist_first: bool) -> None:
    ctl = env.controller
    effects: list[str] = []
    records: set[str] = set()

    async def send_invoice() -> None:
        ctl.tool_start("step-1", "send_invoice")
        effects.append("invoice")
        ctl.tool_commit("step-1", "send_invoice")

    async def persist() -> None:
        await tf.gate(GateKind.PERSIST_WRITE, "checkpoint")
        records.add("step-1")

    async def crash(saver: asyncio.Task[None]) -> None:
        await tf.gate(GateKind.CRASH, "process")
        saver.cancel()  # the process dies: an unfinished checkpoint write is lost

    await send_invoice()
    if persist_first:
        await persist()
    saver = asyncio.create_task(persist())
    await asyncio.gather(saver, crash(saver), return_exceptions=True)
    # resume after the crash: re-run every step without a checkpoint record
    if "step-1" not in records:
        await send_invoice()
    ctl.snapshot_taken()
    ctl.persisted("step-1")
    env.invariant(effects == ["invoice"], f"invoice sent {len(effects)} times")


async def resume_duplication(env: tf.Env) -> None:
    """A step's effect happens, its checkpoint is written in the background, the process
    crashes; on resume the step runs again unless the checkpoint won the race."""
    await _step_with_crash(env, persist_first=False)


async def resume_duplication_twin(env: tf.Env) -> None:
    """Same, but the checkpoint is written before the step is reported done."""
    await _step_with_crash(env, persist_first=True)


# 8. long-plan overdraw (needs one well-placed preemption) -------------------------

PLAN = 12


async def _overdraw(env: tf.Env, *, locked: bool) -> None:
    state = env.state("budget", {"spent": 0, "reserved": 0})
    lock = asyncio.Lock() if locked else None

    async def maybe_locked() -> contextlib.AbstractAsyncContextManager[None]:
        return lock if lock is not None else contextlib.nullcontext()

    async def reserver() -> None:
        async with await maybe_locked():
            with tf.transaction("reserve"):
                left = PLAN - await state.get("spent") - await state.get("reserved")
                await _think()
                if left >= 1:
                    await state.set("reserved", await state.get("reserved") + 1)

    async def planner() -> None:
        for step in range(PLAN):
            async with await maybe_locked():
                with tf.transaction(f"plan-{step}"):
                    left = PLAN - await state.get("spent") - await state.get("reserved")
                    if left >= 1:
                        await state.set("spent", await state.get("spent") + 1)

    await asyncio.gather(reserver(), planner())
    total = state.snapshot()["spent"] + state.snapshot()["reserved"]
    env.invariant(total <= PLAN, f"spent+reserved={total} > budget {PLAN}")


async def long_plan_overdraw(env: tf.Env) -> None:
    """A reserving agent checks the budget, then thinks; a planning agent spends it one
    unit per step. Overdraw needs the whole plan to run inside the reserver's think:
    random scheduling almost never does that, one PCT change point often does."""
    await _overdraw(env, locked=False)


async def long_plan_overdraw_twin(env: tf.Env) -> None:
    await _overdraw(env, locked=True)
