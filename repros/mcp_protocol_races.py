"""Stock MCP Python SDK 2.3.0, no tanglefuzz: three protocol-layer problems, each shown
with plain anyio sleeps. Run: ``uv run python repros/mcp_protocol_races.py``. Exits 1 if
any of them shows (all three do on 2.3.0).

1. python-sdk #3747 (closed upstream 2026-12-14, after 2.3.0): progress callbacks run as
   unawaited tasks, so a callback that awaits finishes out of order and after
   ``call_tool`` returned.
2. python-sdk #3807 (closed upstream 2026-12-11, after 2.3.0): the server keys in-flight
   requests by ``coerce_request_id``, so with ``"7"`` and ``7`` in flight a cancel for
   ``"7"`` cancels ``7``, which never answers.
3. python-sdk #2655 (open): over Streamable HTTP a reused request id overwrites the
   first request's response slot; the first caller never gets an answer.
"""

from __future__ import annotations

import sys
from typing import Any

import anyio
import httpx2
from mcp.client import Client
from mcp.client._memory import InMemoryTransport
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.shared.memory import create_client_server_memory_streams
from mcp.shared.message import SessionMessage
from mcp_types import JSONRPCNotification, JSONRPCRequest

INIT = {
    "protocolVersion": "2025-06-18",
    "capabilities": {},
    "clientInfo": {"name": "repro", "version": "0"},
}


async def progress_order() -> bool:
    server = MCPServer("progress")

    @server.tool()
    async def work(ctx: Context) -> str:
        for p in (1, 2, 3):
            await ctx.report_progress(p, 3)
        return "done"

    events: list[str] = []

    async def on_progress(progress: float, total: float | None, message: str | None) -> None:
        await anyio.sleep(0.01 * (4 - progress))  # a UI update that takes a moment
        events.append(f"progress {progress:g}")

    async with Client(InMemoryTransport(server)) as client:
        await client.call_tool("work", {}, progress_callback=on_progress)
        events.append("returned")
        await anyio.sleep(0.2)
    bad = events != ["progress 1", "progress 2", "progress 3", "returned"]
    print(f"#3747 progress: {events}{'  <- BUG' if bad else ''}")
    return bad


async def cancel_other_id() -> bool:
    server = MCPServer("blocking")
    release = anyio.Event()

    @server.tool()
    async def hold(tag: str) -> str:
        await release.wait()
        return tag

    low = server._lowlevel_server
    answered: list[Any] = []
    async with (
        create_client_server_memory_streams() as ((c_read, c_write), (s_read, s_write)),
        anyio.create_task_group() as tg,
    ):
        tg.start_soon(low.run, s_read, s_write, low.create_initialization_options())

        async def pump() -> None:
            async for item in c_read:
                if isinstance(item, SessionMessage):
                    answered.append(getattr(item.message, "id", None))

        tg.start_soon(pump)

        async def send(message: Any) -> None:
            await c_write.send(SessionMessage(message=message))

        def call(rid: Any, tag: str) -> JSONRPCRequest:
            params = {"name": "hold", "arguments": {"tag": tag}}
            return JSONRPCRequest(jsonrpc="2.0", id=rid, method="tools/call", params=params)

        await send(JSONRPCRequest(jsonrpc="2.0", id="init", method="initialize", params=INIT))
        await anyio.sleep(0.05)
        await send(JSONRPCNotification(jsonrpc="2.0", method="notifications/initialized"))
        await send(call("7", "string id"))
        await send(call(7, "int id"))
        await anyio.sleep(0.05)
        cancel = {"requestId": "7"}
        await send(
            JSONRPCNotification(jsonrpc="2.0", method="notifications/cancelled", params=cancel)
        )
        await anyio.sleep(0.05)
        release.set()
        await anyio.sleep(0.2)
        tg.cancel_scope.cancel()
    got = [rid for rid in answered if rid != "init"]
    bad = 7 not in [r for r in got if isinstance(r, int)]
    print(f"#3807 cancel '7': answered ids {got!r}{'  <- BUG: 7 never answered' if bad else ''}")
    return bad


async def reused_id_over_http() -> bool:
    server = MCPServer("echo")

    @server.tool()
    async def echo(tag: str, delay: float) -> str:
        await anyio.sleep(delay)
        return tag

    headers = {"accept": "application/json, text/event-stream", "content-type": "application/json"}
    manager = StreamableHTTPSessionManager(app=server._lowlevel_server, json_response=True)
    got: dict[str, str] = {}
    async with manager.run():
        transport = httpx2.ASGITransport(app=manager.handle_request)
        async with httpx2.AsyncClient(transport=transport, base_url="http://mcp") as http:
            body = {"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": INIT}
            reply = await http.post("/mcp", headers=headers, json=body)
            headers["mcp-session-id"] = reply.headers["mcp-session-id"]
            headers["mcp-protocol-version"] = "2025-06-18"
            note = {"jsonrpc": "2.0", "method": "notifications/initialized"}
            await http.post("/mcp", headers=headers, json=note)

            async def call(tag: str, delay: float) -> None:
                got[tag] = "no answer within 2 s"
                params = {"name": "echo", "arguments": {"tag": tag, "delay": delay}}
                body = {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": params}
                with anyio.move_on_after(2):
                    reply = await http.post("/mcp", headers=headers, json=body)
                    got[tag] = reply.json()["result"]["content"][0]["text"]

            async with anyio.create_task_group() as tg:
                tg.start_soon(call, "first", 0.3)
                await anyio.sleep(0.05)
                tg.start_soon(call, "second", 0.1)
    bad = got != {"first": "first", "second": "second"}
    print(f"#2655 reused id 5 over HTTP: {got}{'  <- BUG' if bad else ''}")
    return bad


async def main() -> int:
    results = [await progress_order(), await cancel_other_id(), await reused_id_over_http()]
    return 1 if any(results) else 0


if __name__ == "__main__":
    sys.exit(anyio.run(main))
