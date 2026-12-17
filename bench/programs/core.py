"""Framework-free agent programs: the anomaly patterns of docs/DESIGN.md section 4.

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


# 16. approval race: a decision applied to the wrong suspended call ---------------------


async def _approval_race(env: tf.Env, *, keyed: bool) -> None:
    ctl = env.controller
    pending: dict[str, str] = {}  # where the runtime remembers the suspended call
    shown = {aid: asyncio.Event() for aid in ("a1", "a2")}
    released = {call: asyncio.Event() for call in ("c1", "c2")}
    verdict: dict[str, str] = {}

    async def tool_call(aid: str, call: str, name: str) -> None:
        ctl.approval_requested(aid, call)
        await tf.gate(GateKind.ROUTE, f"suspend:{call}")
        pending[aid if keyed else "current"] = call
        shown[aid].set()
        # A call nobody resumes gives up. Under control the timeout fires only once
        # nothing else can run, so its length does not matter; it is short so that
        # stress mode (real time) does not wait long.
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(released[call].wait(), timeout=1)
        if verdict.get(call) == "approve":
            ctl.tool_start(call, name)
            await tf.gate(GateKind.TOOL_START, f"tool:{name}", call_id=call)
            ctl.tool_commit(call, name)

    async def human(aid: str, decision: str) -> None:
        await shown[aid].wait()
        await _think()  # the reviewer reads the prompt
        call = pending[aid if keyed else "current"]
        ctl.approval_resolved(aid, call, decision)
        verdict[call] = decision
        released[call].set()

    await asyncio.gather(
        tool_call("a1", "c1", "read_inbox"),
        tool_call("a2", "c2", "delete_inbox"),
        human("a1", "approve"),
        human("a2", "reject"),
    )


async def approval_race(env: tf.Env) -> None:
    """Two parallel tool calls suspend for approval; the runtime keeps one "current
    suspended call" slot, so a decision can resume the call it was not shown for
    (Mastra #30443, Cloudflare Agents #2845 shapes)."""
    await _approval_race(env, keyed=False)


async def approval_race_twin(env: tf.Env) -> None:
    """Same, with suspended calls keyed by approval id."""
    await _approval_race(env, keyed=True)


# 17. budget overdraw by fan-out ----------------------------------------------------------


async def _budget_fan_out(env: tf.Env, *, reserve: bool) -> None:
    state = env.state("budget", {"usd": 100})
    budget = env.budget("usd", 100)
    lock = asyncio.Lock()

    async def worker(name: str, cost: int) -> None:
        async with lock if reserve else contextlib.nullcontext():
            left = await state.get("usd")
            if left < cost:
                return
            await _think()  # the sub-agent does its (paid) work
            budget.debit(cost)
            await state.set("usd", left - cost)

    await asyncio.gather(*(worker(f"sub-{i}", 40) for i in range(3)))
    budget.balance(state.snapshot()["usd"])


async def budget_fan_out(env: tf.Env) -> None:
    """An orchestrator fans out three sub-agents that each check the shared budget,
    work, then debit it: together they spend more than the budget."""
    await _budget_fan_out(env, reserve=False)


async def budget_fan_out_twin(env: tf.Env) -> None:
    """Same, with check, spend and debit under one lock."""
    await _budget_fan_out(env, reserve=True)


# 18. cross-tenant response leak through a shared transport ----------------------------------


async def _shared_transport(env: tf.Env, *, per_client_ids: bool) -> None:
    replies = env.state("transport")

    async def client(name: str) -> None:
        with tf.tenant(name):
            slot = f"{name}:1" if per_client_ids else "1"  # both clients start at id 1
            await _think()  # the server handles the request
            await replies.set(slot, f"{name} account data")
            await _think()
            await replies.get(slot)

    await asyncio.gather(client("acme"), client("globex"))


async def shared_transport_leak(env: tf.Env) -> None:
    """One server transport serves two clients and routes responses by JSON-RPC id
    alone; colliding ids deliver one client's response to the other (MCP
    CVE-2026-25536, Semantic Kernel #13639 shapes)."""
    await _shared_transport(env, per_client_ids=False)


async def shared_transport_leak_twin(env: tf.Env) -> None:
    """Same, with responses routed by (client, id)."""
    await _shared_transport(env, per_client_ids=True)


# 19. stale cache refresh breaks read-your-writes ------------------------------------------


async def _memory_cache(env: tf.Env, *, versioned: bool) -> None:
    ctl = env.controller
    key = "memory.profile"
    primary: list[tuple[int, str, str | None]] = [(0, "empty", None)]  # (seq, value, wid)
    cache: list[tuple[int, str, str | None]] = [primary[0]]

    async def write(value: str) -> None:
        await tf.gate(GateKind.STATE_WRITE, key)
        wid = ctl.write(key, value)
        primary[0] = (primary[0][0] + 1, value, wid)
        cache[0] = primary[0]  # write-through

    async def read() -> None:
        await tf.gate(GateKind.STATE_READ, key)
        _, value, wid = cache[0]
        ctl.read(key, value, version=wid)

    async def refresher() -> None:
        await tf.gate(GateKind.STATE_READ, key)
        snapshot = primary[0]
        await _think()  # the refresh round-trips to the backing store
        if not versioned or snapshot[0] > cache[0][0]:
            cache[0] = snapshot

    async def agent() -> None:
        with tf.session("user-1"):
            await write("prefers email")
            await _think()
            await read()
            await _think()
            await read()

    await asyncio.gather(agent(), refresher())


async def memory_cache_regression(env: tf.Env) -> None:
    """A memory store with a write-through cache and a background refresher: a refresh
    that read the store before the agent's write installs its older snapshot after it,
    so the agent stops seeing its own write."""
    await _memory_cache(env, versioned=False)


async def memory_cache_regression_twin(env: tf.Env) -> None:
    """Same, but the refresher installs a snapshot only if it is newer."""
    await _memory_cache(env, versioned=True)


# 20. cancel racing completion ------------------------------------------------------------


async def _cancel_race(env: tf.Env, *, final: bool) -> None:
    ctl = env.controller
    status = {"cancelled": False, "responded": False}

    async def handler(rid: str) -> None:
        await _think()  # the tool runs
        cancelled = status["cancelled"]
        if not final:
            await tf.gate(GateKind.ROUTE, f"rpc:send:{rid}")  # serialize the result
            if cancelled:
                return
        elif status["cancelled"]:
            return
        status["responded"] = True
        ctl.response_received(rid)

    async def stop_button(rid: str) -> None:
        await _think()  # the user hits stop
        ctl.cancel_sent(rid)
        await tf.gate(GateKind.ROUTE, f"rpc:cancel:{rid}")
        if final and status["responded"]:
            return  # too late: the response is out, nothing to acknowledge
        status["cancelled"] = True
        ctl.cancel_acked(rid)

    ctl.request_sent("req-1")
    await asyncio.gather(handler("req-1"), stop_button("req-1"))


async def cancel_race(env: tf.Env) -> None:
    """A JSON-RPC handler checks for cancellation, then sends its result after an await;
    a cancel acknowledged in between is not final."""
    await _cancel_race(env, final=False)


async def cancel_race_twin(env: tf.Env) -> None:
    """Same, with the check and the send (and the check and the acknowledgement)
    atomic, so exactly one of them wins."""
    await _cancel_race(env, final=True)
