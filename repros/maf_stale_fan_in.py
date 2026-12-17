"""Stock Microsoft Agent Framework, no tanglefuzz: a reused workflow's fan-in mixes in a
message from an earlier run.

Run 1 sends only through branch ``a`` (branch ``b`` sends nothing), so the fan-in to
``join`` never fires and keeps ``a``'s message buffered. Run 2 on the same instance then
delivers ``['a:skip-b', 'a:two', 'b:two']`` to ``join``: one value from run 1. Matches
the "stale fan-in on a reused workflow" entry for MAF #9849 in docs/SCOPE.md.
agent-framework-core 1.20.0, 1.27.0 and 1.28.0 all show it.

Exits 1 if the bug reproduces and 0 if it does not (fixed).
"""

from __future__ import annotations

import asyncio

from agent_framework import WorkflowBuilder, WorkflowContext, executor


@executor(id="start")
async def start(msg: str, ctx: WorkflowContext[str]) -> None:
    await ctx.send_message(msg)


@executor(id="a")
async def a(msg: str, ctx: WorkflowContext[str]) -> None:
    await ctx.send_message(f"a:{msg}")


@executor(id="b")
async def b(msg: str, ctx: WorkflowContext[str]) -> None:
    if msg != "skip-b":
        await ctx.send_message(f"b:{msg}")


@executor(id="join")
async def join(msgs: list[str], ctx: WorkflowContext[str, list[str]]) -> None:
    await ctx.yield_output(sorted(msgs))


async def main() -> int:
    workflow = (
        WorkflowBuilder(start_executor=start)
        .add_fan_out_edges(start, [a, b])
        .add_fan_in_edges([a, b], join)
        .build()
    )
    first = (await workflow.run("skip-b")).get_outputs()
    second = (await workflow.run("two")).get_outputs()
    print("run 1:", first)
    print("run 2:", second, "(expected [['a:two', 'b:two']])")
    return 0 if second == [["a:two", "b:two"]] else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
