"""Stock MCP Python SDK 1.30.0 (the latest 1.x release), no tanglefuzz: python-sdk #2416
(open), a ``notifications/cancelled`` racing the handler's completion crashes the server.

This needs the 1.x line, which the project environment does not have (it pins 2.3.0):

    uv run --no-project --with mcp==1.30.0 python repros/mcp_v1_cancel_race.py

The tool waits on an event. The client sends the cancel and, in the same loop tick, sets
the event. The server's receive loop runs first: ``RequestResponder.cancel()`` cancels the
handler's scope, marks the request completed and answers "Request cancelled". The
handler's await has already completed, so anyio does not interrupt it; it returns, and
``respond()`` hits ``assert not self._completed`` ("Request already responded to"). The
assertion escapes the server's task group and the server stops: the follow-up ping cannot
even be sent. Exits 1 when the crash happens. On 2.x the v1 responder is gone; see
``tests/adapters/mcp_programs.py::cancel_races_completion``.
"""

from __future__ import annotations

import sys
import traceback
from typing import Any

import anyio
from mcp.server.fastmcp import FastMCP  # type: ignore[import-not-found, unused-ignore]
from mcp.shared.memory import create_client_server_memory_streams
from mcp.shared.message import SessionMessage
from mcp.types import (  # type: ignore[attr-defined, unused-ignore]
    JSONRPCMessage,
    JSONRPCNotification,
    JSONRPCRequest,
)

INIT = {
    "protocolVersion": "2025-06-18",
    "capabilities": {},
    "clientInfo": {"name": "repro", "version": "0"},
}


async def main() -> int:
    server = FastMCP("racer")
    release = anyio.Event()

    @server.tool()
    async def job() -> str:
        await release.wait()
        return "done"

    low = server._mcp_server
    crashes: list[BaseException] = []
    answers: list[Any] = []
    server_gone = False
    async with (
        create_client_server_memory_streams() as ((c_read, c_write), (s_read, s_write)),
        anyio.create_task_group() as tg,
    ):

        async def serve() -> None:
            try:
                await low.run(s_read, s_write, low.create_initialization_options())
            except BaseException as exc:
                crashes.append(exc)

        async def pump() -> None:
            async for item in c_read:
                if isinstance(item, SessionMessage):
                    answers.append(getattr(item.message.root, "id", None))

        tg.start_soon(serve)
        tg.start_soon(pump)

        async def send(message: Any) -> None:
            await c_write.send(SessionMessage(JSONRPCMessage(message)))

        await send(JSONRPCRequest(jsonrpc="2.0", id=0, method="initialize", params=INIT))
        await anyio.sleep(0.05)
        await send(JSONRPCNotification(jsonrpc="2.0", method="notifications/initialized"))
        params = {"name": "job", "arguments": {}}
        await send(JSONRPCRequest(jsonrpc="2.0", id=1, method="tools/call", params=params))
        await anyio.sleep(0.05)
        cancel = {"requestId": 1}
        await send(
            JSONRPCNotification(jsonrpc="2.0", method="notifications/cancelled", params=cancel)
        )
        release.set()  # same tick: the handler completes as the cancel is processed
        await anyio.sleep(0.2)
        try:
            await send(JSONRPCRequest(jsonrpc="2.0", id=2, method="ping"))
            await anyio.sleep(0.2)
        except anyio.BrokenResourceError:
            server_gone = True
        tg.cancel_scope.cancel()
    for exc in crashes:
        print("".join(traceback.format_exception(exc))[-700:])
    print(f"answered ids: {answers}; server gone before ping: {server_gone}")
    crashed = server_gone or bool(crashes)
    print("#2416 reproduced: server crashed" if crashed else "#2416 not reproduced")
    return 1 if crashed else 0


if __name__ == "__main__":
    sys.exit(anyio.run(main))
