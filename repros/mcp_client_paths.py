"""Stock MCP Python SDK 2.3.0, no tanglefuzz: the high-level in-process client
``Client(server)``. Run: ``uv run python repros/mcp_client_paths.py``. Exits 1 if a bug
shows (two do on 2.3.0).

1. python-sdk #3747 through ``Client(server, mode="legacy")`` (in-memory JSON-RPC):
   progress callbacks finish out of order and after ``call_tool`` returned.
2. The same program through ``Client(server)`` (default ``mode="auto"``,
   ``DirectDispatcher``): callbacks are awaited inline, in order. Not a bug.
3. Two concurrent ``call_tool`` through ``Client(server)`` on a tool that reads, awaits
   and writes server state: one update is lost (user-code race, not an SDK bug).
"""

from __future__ import annotations

import sys

import anyio
from mcp.client import Client
from mcp.server.mcpserver import Context, MCPServer


def progress_server() -> MCPServer:
    server = MCPServer("progress")

    @server.tool()
    async def work(ctx: Context) -> str:
        for p in (1, 2, 3):
            await ctx.report_progress(p, 3)
        return "done"

    return server


async def progress_order(mode: str) -> list[str]:
    events: list[str] = []

    async def on_progress(progress: float, total: float | None, message: str | None) -> None:
        await anyio.sleep(0.01 * (4 - progress))  # a UI update that takes a moment
        events.append(f"progress {progress:g}")

    async with Client(progress_server(), mode=mode) as client:
        await client.call_tool("work", {}, progress_callback=on_progress)
        events.append("returned")
        await anyio.sleep(0.2)
    return events


async def counter() -> int:
    server = MCPServer("counter")
    visits = [0]

    @server.tool()
    async def add_visit() -> int:
        n = visits[0]
        await anyio.sleep(0.01)  # e.g. a database round trip
        visits[0] = n + 1
        return n + 1

    async with Client(server) as client, anyio.create_task_group() as tg:
        for _ in range(2):
            tg.start_soon(client.call_tool, "add_visit", {})
    return visits[0]


async def main() -> int:
    want = ["progress 1", "progress 2", "progress 3", "returned"]
    legacy = await progress_order("legacy")
    direct = await progress_order("auto")
    visits = await counter()
    print(
        f"#3747 via Client(server, mode='legacy'): {legacy}{'  <- BUG' if legacy != want else ''}"
    )
    print(f"#3747 via Client(server): {direct}{'  <- BUG' if direct != want else ''}")
    print(
        f"parallel tool counter via Client(server): visits={visits}" + ("  <- BUG" * (visits != 2))
    )
    return 1 if legacy != want or visits != 2 else 0


if __name__ == "__main__":
    sys.exit(anyio.run(main))
