"""Framework-free agent programs: the anomaly patterns of docs/SCOPE.md section 8.

Each agent step is an "LLM call" (an ``llm.deliver`` gate) between reads and writes of
shared state, which is how real agents hold a snapshot for seconds. Every bug program
has a ``*_twin`` that fixes it the way an application would.
"""

from __future__ import annotations

import asyncio
import contextlib
from typing import Any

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
    env.outcome(state.snapshot())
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
    env.outcome(state.snapshot())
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
    env.observe("state", state.snapshot())
    env.observe("seen", seen)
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
    env.observe("state", state.snapshot())
    env.observe("seen", seen)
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
    env.outcome(snap)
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
    env.outcome(snap)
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
    env.outcome(effects)
    env.invariant(effects == ["cancel_order", "refund"], f"effects ran as {effects}")


async def refund_before_cancel_twin(env: tf.Env) -> None:
    effects: list[str] = []
    calls = [("call_0", "cancel_order"), ("call_1", "refund")]
    for i, (cid, name) in enumerate(calls):
        await _tool(env, cid, name, i, effects)
    env.outcome(effects)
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
    env.outcome(ledger)
    env.invariant(ledger == ["charge"], f"charged {len(ledger)} times")


async def retry_double_charge_twin(env: tf.Env) -> None:
    """Same, with an idempotency key."""
    ledger = await _retrying_agent(env, set())
    env.outcome(ledger)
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
    env.observe("state", state.snapshot())
    env.observe("worked", worked)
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
    env.observe("state", state.snapshot())
    env.observe("worked", worked)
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
    env.observe("effects", effects)
    env.observe("records", sorted(records))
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
    env.outcome(state.snapshot())
    env.invariant(total <= PLAN, f"spent+reserved={total} > budget {PLAN}")


async def long_plan_overdraw(env: tf.Env) -> None:
    """A reserving agent checks the budget, then thinks; a planning agent spends it one
    unit per step. Overdraw needs the whole plan to run inside the reserver's think:
    random scheduling almost never does that, one PCT change point often does."""
    await _overdraw(env, locked=False)


async def long_plan_overdraw_twin(env: tf.Env) -> None:
    await _overdraw(env, locked=True)


# 9. stale message list ------------------------------------------------------------


async def _summarize_thread(env: tf.Env, *, locked: bool) -> None:
    state = env.state("thread", {"messages": ("hi",)})
    lock = asyncio.Lock()

    async def guarded(fn: Any) -> None:
        if locked:
            async with lock:
                await fn()
        else:
            await fn()

    async def user() -> None:
        async def body() -> None:
            with tf.transaction("user"):
                msgs = await state.get("messages")
                await state.set("messages", (*msgs, "order #7 is wrong"))

        await guarded(body)

    async def summarizer() -> None:
        async def body() -> None:
            with tf.transaction("summarizer"):
                msgs = await state.get("messages")
                await _think()  # the summary call sees the list as it was read
                await state.set("messages", (f"summary of {len(msgs)}",))

        await guarded(body)

    await asyncio.gather(summarizer(), user())
    msgs = state.snapshot()["messages"]
    env.outcome(state.snapshot())
    env.invariant(
        "order #7 is wrong" in msgs or msgs == ("summary of 2",), f"user message lost: {msgs}"
    )


async def stale_message_list(env: tf.Env) -> None:
    """A summarizer compacts the message list while a user message arrives: the compacted
    list overwrites the new message."""
    await _summarize_thread(env, locked=False)


async def stale_message_list_twin(env: tf.Env) -> None:
    await _summarize_thread(env, locked=True)


# 10. lost update among noise --------------------------------------------------------


async def _noisy(env: tf.Env, *, locked: bool) -> None:
    state = env.state("crm", {"credits": 0, **{f"note{i}": 0 for i in range(4)}})
    lock = asyncio.Lock()

    async def bump(name: str) -> None:
        async with lock if locked else contextlib.nullcontext():
            with tf.transaction(f"bump-{name}"):
                n = await state.get("credits")
                await _think()
                await state.set("credits", n + 1)

    async def noise(i: int) -> None:
        for step in range(4):
            with tf.transaction(f"noise-{i}-{step}"):
                await state.set(f"note{i}", await state.get(f"note{i}") + 1)

    await asyncio.gather(
        *(noise(i) for i in range(2)), bump("a"), *(noise(i) for i in (2, 3)), bump("b")
    )
    n = state.snapshot()["credits"]
    env.outcome(state.snapshot())
    env.invariant(n == 2, f"credits={n}")


async def noisy_lost_update(env: tf.Env) -> None:
    """A lost update between two agents while four unrelated agents keep the scheduler
    busy on their own keys."""
    await _noisy(env, locked=False)


async def noisy_lost_update_twin(env: tf.Env) -> None:
    await _noisy(env, locked=True)


# 11. approval revoked before the effect --------------------------------------------


async def _approval(env: tf.Env, *, recheck: bool) -> None:
    ctl = env.controller
    state = env.state("approval", {"approved": False})
    lock = asyncio.Lock()
    executed: list[bool] = []  # was the approval still in force when the effect ran?

    async def approver() -> None:
        async with lock:
            with tf.transaction("approve"):
                await state.set("approved", True)

    async def revoker() -> None:
        await _think()  # a reviewer changes their mind
        async with lock:
            with tf.transaction("revoke"):
                await state.set("approved", False)

    async def executor() -> None:
        with tf.transaction("check"):
            ok = await state.get("approved")
        if not ok:
            return
        await _think()  # the agent prepares the call
        async with lock:
            with tf.transaction("execute"):
                if recheck and not await state.get("approved"):
                    return
                ctl.tool_start("wire-1", "wire_transfer")
                executed.append(state.snapshot()["approved"])
                ctl.tool_commit("wire-1", "wire_transfer")

    await approver()
    await asyncio.gather(executor(), revoker())
    env.observe("state", state.snapshot())
    env.observe("executed", executed)
    env.invariant(all(executed), "wire transfer ran after its approval was revoked")


async def approval_revoked(env: tf.Env) -> None:
    """An agent checks a human approval, prepares a tool call, then runs it; the approval
    can be revoked in between (a check-then-act across an LLM call)."""
    await _approval(env, recheck=False)


async def approval_revoked_twin(env: tf.Env) -> None:
    """The executor re-checks the approval under the same lock as the effect."""
    await _approval(env, recheck=True)


# 12. cancel between effect and persistence --------------------------------------------


async def _cancelled_turn(env: tf.Env, *, shield: bool) -> None:
    ctl = env.controller
    records: set[str] = set()

    async def turn() -> None:
        ctl.tool_start("t-1", "create_ticket")
        await tf.gate(GateKind.TOOL_START, "tool:create_ticket")
        ctl.tool_commit("t-1", "create_ticket")
        await tf.gate(GateKind.PERSIST_WRITE, "session")
        records.add("t-1")

    async def run() -> None:
        if shield:
            await asyncio.shield(task)
        else:
            await task

    task = asyncio.ensure_future(turn())
    runner = asyncio.ensure_future(run())

    async def user_cancels() -> None:
        await tf.gate(GateKind.CRASH, "user-cancel")
        runner.cancel()
        if not shield:
            task.cancel()

    await asyncio.gather(runner, user_cancels(), return_exceptions=True)
    if shield and not task.done():
        await task
    ctl.snapshot_taken()
    for call in sorted(records):
        ctl.persisted(call)
    ran = [op.key for op in env.history if op.f == "tool" and op.type is tf.OpType.OK]
    env.observe("effects", ran)
    env.observe("records", sorted(records))


async def cancel_lost_effect(env: tf.Env) -> None:
    """A user cancels a turn after its tool ran but before the turn was saved: the effect
    happened and the session does not know (the O4 shape)."""
    await _cancelled_turn(env, shield=False)


async def cancel_lost_effect_twin(env: tf.Env) -> None:
    """The turn is shielded: cancellation stops the caller, the save still completes."""
    await _cancelled_turn(env, shield=True)


# 13. fan-in on an early signal ------------------------------------------------------


async def _fan_in(env: tf.Env, *, signal_last: bool) -> None:
    state = env.state("research", {"done-a": False, "done-b": False, "a": None, "b": None})
    seen: list[Any] = []
    signals = {"a": asyncio.Event(), "b": asyncio.Event()}

    async def worker(name: str) -> None:
        if signal_last:
            with tf.transaction(f"result-{name}"):
                await state.set(name, f"{name}-findings")
        with tf.transaction(f"signal-{name}"):
            await state.set(f"done-{name}", True)
        signals[name].set()
        if not signal_last:
            await _think()
            with tf.transaction(f"result-{name}"):
                await state.set(name, f"{name}-findings")

    async def join() -> None:
        for event in signals.values():
            await event.wait()
        with tf.transaction("check-done"):
            assert await state.get("done-a")
            assert await state.get("done-b")
        with tf.transaction("join"):
            seen.extend([await state.get("a"), await state.get("b")])

    await asyncio.gather(worker("a"), worker("b"), join())
    env.observe("state", state.snapshot())
    env.observe("seen", seen)
    env.invariant(None not in seen, f"join read {seen}")


async def early_signal_fan_in(env: tf.Env) -> None:
    """Workers mark themselves done before writing their result; the join can read a
    missing result."""
    await _fan_in(env, signal_last=False)


async def early_signal_fan_in_twin(env: tf.Env) -> None:
    await _fan_in(env, signal_last=True)


# 14. duplicate memory ------------------------------------------------------------


async def _remember(env: tf.Env, *, locked: bool) -> None:
    state = env.state("memory", {"facts": ()})
    lock = asyncio.Lock()

    async def agent(name: str) -> None:
        async with lock if locked else contextlib.nullcontext():
            with tf.transaction(name):
                facts = await state.get("facts")
                if "user prefers email" not in facts:
                    await _think()  # an embedding / dedupe call
                    facts = await state.get("facts")
                    await state.set("facts", (*facts, "user prefers email"))

    await asyncio.gather(agent("a"), agent("b"))
    facts = state.snapshot()["facts"]
    env.outcome(state.snapshot())
    env.invariant(len(facts) == 1, f"memory holds {facts}")


async def duplicate_memory(env: tf.Env) -> None:
    """Two agents check that a fact is not in memory, then add it: a duplicate record."""
    await _remember(env, locked=False)


async def duplicate_memory_twin(env: tf.Env) -> None:
    await _remember(env, locked=True)
