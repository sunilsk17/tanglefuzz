"""MCP Python SDK programs used by the adapter tests and the known-bug corpus.

Client and server share one process: the SDK's in-memory transport, a raw JSON-RPC peer
(:func:`tanglefuzz.adapters.mcp.raw_connection`) for ids the SDK client would refuse to
send, or Streamable HTTP served through an in-process ASGI transport.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any

import anyio
import httpx2
from mcp.client import Client
from mcp.client._memory import InMemoryTransport
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager

import tanglefuzz as tf
from tanglefuzz.adapters import mcp as tmcp

WAIT = 30.0  # virtual seconds a caller waits for an answer before giving up


async def _think() -> None:
    await tf.gate(tf.GateKind.LLM_DELIVER)


# --- #3747: progress callbacks out of order and after the response ----------------------


def _progress_server() -> MCPServer:
    server = MCPServer("progress")

    @server.tool()
    async def work(ctx: Context) -> str:
        for p in (1, 2, 3):
            await ctx.report_progress(p, 3)
        return "done"

    return server


async def progress_after_result(env: tf.Env) -> None:
    """python-sdk #3747 (closed 2026-12-14, after 2.3.0): each ``notifications/progress``
    spawns its own callback task and nothing waits for it, so a callback that awaits
    (updates a UI, writes a log) can finish out of order or after ``call_tool``
    returned."""
    events: list[str] = []

    async def on_progress(progress: float, total: float | None, message: str | None) -> None:
        await _think()  # the UI update
        events.append(f"progress {progress:g}")

    async with Client(InMemoryTransport(_progress_server())) as client:
        await client.call_tool("work", {}, progress_callback=on_progress)
        events.append("returned")
        await anyio.sleep(1)  # let stragglers land
    want = ["progress 1", "progress 2", "progress 3", "returned"]
    env.invariant(events == want, f"events {events}")


async def progress_after_result_twin(env: tf.Env) -> None:
    """The workaround on 2.3.0: the callback does not await. It hands each update to one
    ordered consumer, which the caller drains after ``call_tool`` returns."""
    events: list[str] = []
    send, receive = anyio.create_memory_object_stream[float](10)

    async def on_progress(progress: float, total: float | None, message: str | None) -> None:
        send.send_nowait(progress)

    async def consumer() -> None:
        async with receive:
            async for progress in receive:
                await _think()  # the UI update
                events.append(f"progress {progress:g}")

    async with anyio.create_task_group() as tg:
        tg.start_soon(consumer)
        async with Client(InMemoryTransport(_progress_server())) as client:
            await client.call_tool("work", {}, progress_callback=on_progress)
        send.close()
    events.append("returned")
    want = ["progress 1", "progress 2", "progress 3", "returned"]
    env.invariant(events == want, f"events {events}")


# --- #3807: a cancel for "7" kills request 7 -----------------------------------------------


async def _until(condition: Callable[[], bool]) -> None:
    while not condition():
        await anyio.sleep(0.1)


def _blocking_server(release: anyio.Event, started: list[str]) -> MCPServer:
    server = MCPServer("blocking")

    @server.tool()
    async def hold(tag: str) -> str:
        started.append(tag)
        await release.wait()
        return tag

    return server


async def _cancel_one_of_two(env: tf.Env, first: Any, second: Any) -> None:
    env.check(tmcp.cancel_targets)
    release = anyio.Event()
    started: list[str] = []
    async with tmcp.raw_connection(_blocking_server(release, started)) as peer:
        await peer.initialize()
        await peer.call_tool(first, "hold", {"tag": "first"})
        await peer.call_tool(second, "hold", {"tag": "second"})
        with anyio.move_on_after(WAIT):
            await _until(lambda: len(started) == 2)
        await peer.cancel(first)
        await anyio.sleep(1)  # the cancel is delivered and applied
        release.set()
        with anyio.move_on_after(WAIT):
            await peer.wait_for(lambda: bool(peer.answers(second)))
        answered = [repr(m.id) for m in peer.received if getattr(m, "id", None) != "init"]
    env.invariant(
        bool(peer.answers(second)),
        f"cancel for {first!r} left {second!r} unanswered; answered: {answered}",
    )


async def cancel_hits_other_id(env: tf.Env) -> None:
    """python-sdk #3807 (closed 2026-12-11, after 2.3.0): the server keys in-flight
    requests by ``coerce_request_id``, so ``"7"`` and ``7`` share a slot. A cancel for
    ``"7"`` cancels ``7``, which never answers, while ``"7"`` runs to completion."""
    await _cancel_one_of_two(env, "7", 7)


async def cancel_hits_other_id_twin(env: tf.Env) -> None:
    """Ids that do not coerce to one another: the cancel hits only its target."""
    await _cancel_one_of_two(env, "seven", 7)


# --- #2416: a cancel racing the handler's completion (v1 crash) ---------------------------


async def cancel_races_completion(env: tf.Env) -> None:
    """python-sdk #2416 (open; reported on 1.27.0): a ``notifications/cancelled`` that
    arrives after the handler returned but before the answer was written crashed the
    v1 server (``AssertionError: Request already responded to``). On 2.x the dispatcher
    drops the request from ``_in_flight`` before it can yield, so a late cancel is
    ignored. Each schedule delivers the cancel at a different point; the server must
    stay up and answer the next call."""
    env.check(tmcp.cancel_targets)
    server = MCPServer("racer")
    done: list[str] = []

    @server.tool()
    async def job(tag: str) -> str:
        await _think()
        done.append(tag)
        return tag

    async with Client(InMemoryTransport(server)) as client:
        async with anyio.create_task_group() as tg:

            async def call() -> None:
                await client.call_tool("job", {"tag": "a"})

            async def user_cancels() -> None:
                await tf.gate(tf.GateKind.CRASH, "cancel")
                tg.cancel_scope.cancel()

            tg.start_soon(call)
            tg.start_soon(user_cancels)
        with anyio.move_on_after(WAIT):
            after = await client.call_tool("job", {"tag": "b"})
    env.invariant("b" in done, f"server stopped answering after the cancel: done={done}")
    env.invariant(
        not after.is_error if "b" in done else True, f"follow-up call failed: {after.content}"
    )


# --- #2655: a reused JSON-RPC id over Streamable HTTP loses a request --------------------

HEADERS = {"accept": "application/json, text/event-stream", "content-type": "application/json"}


def _echo_server() -> MCPServer:
    server = MCPServer("echo")

    @server.tool()
    async def echo(tag: str) -> str:
        await _think()
        return tag

    return server


@asynccontextmanager
async def _http_session(
    server: MCPServer, *, stateless: bool = False, json_response: bool = True
) -> AsyncIterator[Callable[[dict[str, Any]], Any]]:
    """Serve ``server`` over Streamable HTTP in process and yield ``post(body)``, which
    returns the JSON-RPC messages of the reply (JSON or SSE). Stateful sessions are
    initialized first."""
    manager = StreamableHTTPSessionManager(
        app=server._lowlevel_server, json_response=json_response, stateless=stateless
    )
    async with manager.run():
        transport = httpx2.ASGITransport(app=manager.handle_request)
        async with httpx2.AsyncClient(transport=transport, base_url="http://mcp") as http:
            headers = dict(HEADERS)

            async def post(body: dict[str, Any]) -> list[dict[str, Any]]:
                reply = await http.post("/mcp", headers=headers, json=body)
                if reply.status_code == 202 or not reply.text:
                    return []
                if reply.headers.get("content-type", "").startswith("text/event-stream"):
                    return [
                        json.loads(line[5:])
                        for line in reply.text.splitlines()
                        if line.startswith("data:") and line[5:].strip()
                    ]
                return [reply.json()]

            if not stateless:
                init = {"jsonrpc": "2.0", "id": 0, "method": "initialize"}
                reply = await http.post(
                    "/mcp", headers=headers, json={**init, "params": tmcp.INIT_PARAMS}
                )
                headers["mcp-session-id"] = reply.headers["mcp-session-id"]
                headers["mcp-protocol-version"] = tmcp.INIT_PARAMS["protocolVersion"]
                await post({"jsonrpc": "2.0", "method": "notifications/initialized"})
            else:
                headers["mcp-protocol-version"] = tmcp.INIT_PARAMS["protocolVersion"]
            yield post


async def _two_calls_over_http(env: tf.Env, ids: tuple[int, int]) -> None:
    got: dict[str, list[str]] = {}
    async with _http_session(_echo_server()) as post:

        async def call(request_id: int, tag: str) -> None:
            await tf.gate(tf.GateKind.ROUTE, tmcp.key(request_id), op="http-post", tag=tag)
            body = {
                "jsonrpc": "2.0",
                "id": request_id,
                "method": "tools/call",
                "params": {"name": "echo", "arguments": {"tag": tag}},
            }
            got[tag] = []
            with anyio.move_on_after(WAIT):
                for message in await post(body):
                    content = message.get("result", {}).get("content", [])
                    got[tag].extend(c.get("text", "") for c in content)

        async with anyio.create_task_group() as tg:
            tg.start_soon(call, ids[0], "first")
            tg.start_soon(call, ids[1], "second")
    for tag in ("first", "second"):
        env.invariant(got[tag] == [tag], f"caller {tag!r} got {got[tag]} (all: {got})")


async def reused_id_over_http(env: tf.Env) -> None:
    """python-sdk #2655 (open): the Streamable HTTP server keys each POST's response
    stream by ``str(id)`` and overwrites the slot when a client reuses an id while the
    first request is in flight. One caller never gets an answer, and the other can get
    the wrong request's result. Reusing an id is a client protocol violation, but the
    server neither rejects it nor logs it."""
    await _two_calls_over_http(env, (5, 5))


async def reused_id_over_http_twin(env: tf.Env) -> None:
    """Distinct ids, as the SDK client sends them: each caller gets its own answer."""
    await _two_calls_over_http(env, (5, 6))


# --- CVE-2026-25536 (TypeScript SDK): one server shared by two clients -------------------


def _tagging_server() -> MCPServer:
    server = MCPServer("shared")

    @server.tool()
    async def whoami(tag: str, ctx: Context) -> str:
        await _think()
        await ctx.report_progress(1, 1, f"progress for {tag}")
        return tag

    return server


async def shared_server_isolation(env: tf.Env) -> None:
    """CVE-2026-25536 / GHSA-345p-7cg4-v4c7 is in the TypeScript SDK: a server or
    transport instance shared by clients sends a handler's mid-request messages to
    whichever client the shared reference points at. The Python analogue: one
    ``MCPServer`` serving two clients at once, each call sending a progress notification
    while it runs. Every message must reach only the client that asked."""
    server = _tagging_server()
    seen: dict[str, list[str]] = {"alice": [], "bob": []}

    async def client(tag: str) -> None:
        async def on_progress(progress: float, total: float | None, message: str | None) -> None:
            seen[tag].append(str(message))

        async with Client(InMemoryTransport(server)) as c:
            result = await c.call_tool("whoami", {"tag": tag}, progress_callback=on_progress)
            seen[tag].extend(getattr(part, "text", "") for part in result.content)
        await anyio.sleep(1)

    async with anyio.create_task_group() as tg:
        tg.start_soon(client, "alice")
        tg.start_soon(client, "bob")
    for tag, messages in seen.items():
        foreign = [m for m in messages if not m.endswith(tag)]
        env.invariant(not foreign, f"{tag} received {foreign}")
        env.invariant(len(messages) == 2, f"{tag} received {messages}")


async def shared_http_manager_isolation(env: tf.Env) -> None:
    """The HTTP form of the same check: one stateless Streamable HTTP session manager
    (a fresh transport per request) serves two clients that both use request id 1, the
    collision behind CVE-2026-111770. Each SSE reply must carry only its own messages."""
    seen: dict[str, list[str]] = {}
    async with _http_session(_tagging_server(), stateless=True, json_response=False) as post:

        async def client(tag: str) -> None:
            await tf.gate(tf.GateKind.ROUTE, tmcp.key(1), op="http-post", tag=tag)
            body = {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {
                    "name": "whoami",
                    "arguments": {"tag": tag},
                    "_meta": {"progressToken": 1},
                },
            }
            seen[tag] = []
            for message in await post(body):
                params = message.get("params", {})
                if "data" in params:
                    seen[tag].append(str(params["data"]))
                elif "message" in params:
                    seen[tag].append(str(params["message"]))
                for part in message.get("result", {}).get("content", []):
                    seen[tag].append(part.get("text", ""))

        async with anyio.create_task_group() as tg:
            tg.start_soon(client, "alice")
            tg.start_soon(client, "bob")
    for tag, messages in seen.items():
        foreign = [m for m in messages if not m.endswith(tag)]
        env.invariant(not foreign, f"{tag} received {foreign}")
        env.invariant(len(messages) == 2, f"{tag} received {messages}")


# --- parallel tool calls on one session: read-modify-write of server state ---------------


def _counter_server(env: tf.Env, lock: anyio.Lock | None) -> tuple[MCPServer, tf.SharedState]:
    server = MCPServer("counter")
    state = env.state("server", {"visits": 0})

    async def bump() -> int:
        n = await state.get("visits")
        await _think()  # e.g. a database round trip
        await state.set("visits", n + 1)
        return int(n + 1)

    @server.tool()
    async def add_visit() -> int:
        if lock is None:
            return await bump()
        async with lock:
            return await bump()

    return server, state


async def _parallel_calls(env: tf.Env, lock: anyio.Lock | None) -> None:
    server, state = _counter_server(env, lock)
    async with Client(InMemoryTransport(server)) as client, anyio.create_task_group() as tg:
        for _ in range(2):
            tg.start_soon(client.call_tool, "add_visit", {})
    visits = state.snapshot()["visits"]
    env.invariant(visits == 2, f"visits={visits}")


async def parallel_tool_counter(env: tf.Env) -> None:
    """Two concurrent ``tools/call`` on one session run as concurrent server tasks; a
    tool that reads, awaits and writes shared server state loses an update."""
    await _parallel_calls(env, None)


async def parallel_tool_counter_twin(env: tf.Env) -> None:
    """The same tool under a lock."""
    await _parallel_calls(env, anyio.Lock())


# --- the high-level in-process client: Client(server), DirectDispatcher -----------------


async def _parallel_calls_direct(env: tf.Env, lock: anyio.Lock | None) -> None:
    server, state = _counter_server(env, lock)
    async with Client(server) as client, anyio.create_task_group() as tg:
        for _ in range(2):
            tg.start_soon(client.call_tool, "add_visit", {})
    visits = state.snapshot()["visits"]
    env.invariant(visits == 2, f"visits={visits}")


async def parallel_tool_counter_direct(env: tf.Env) -> None:
    """``parallel_tool_counter`` through ``Client(server)``, the SDK's documented
    in-process client. Its default ``mode="auto"`` uses a ``DirectDispatcher`` pair (no
    JSON-RPC, no streams); each call still runs the tool in its own caller task, so the
    read-await-write loses an update the same way."""
    await _parallel_calls_direct(env, None)


async def parallel_tool_counter_direct_twin(env: tf.Env) -> None:
    """The same tool under a lock, through ``Client(server)``."""
    await _parallel_calls_direct(env, anyio.Lock())


async def _progress_events(env: tf.Env, client: Client) -> list[str]:
    events: list[str] = []

    async def on_progress(progress: float, total: float | None, message: str | None) -> None:
        await _think()  # the UI update
        events.append(f"progress {progress:g}")

    await client.call_tool("work", {}, progress_callback=on_progress)
    events.append("returned")
    await anyio.sleep(1)  # let stragglers land
    return events


async def progress_in_order_direct(env: tf.Env) -> None:
    """#3747's program through ``Client(server)``: the direct dispatcher awaits each
    progress callback inline in the server handler, so callbacks run in order and before
    ``call_tool`` returns. #3747 is specific to the JSON-RPC paths."""
    async with Client(_progress_server()) as client:
        events = await _progress_events(env, client)
    want = ["progress 1", "progress 2", "progress 3", "returned"]
    env.invariant(events == want, f"events {events}")


async def progress_after_result_legacy(env: tf.Env) -> None:
    """#3747 through ``Client(server, mode="legacy")``: the high-level client over the
    SDK's in-memory JSON-RPC transport, where the bug reproduces."""
    async with Client(_progress_server(), mode="legacy") as client:
        events = await _progress_events(env, client)
    want = ["progress 1", "progress 2", "progress 3", "returned"]
    env.invariant(events == want, f"events {events}")


async def progress_handoff_any_start_order(env: tf.Env) -> None:
    """``progress_after_result_twin`` with :func:`tmcp.gate_progress`: each spawned
    callback parks before it starts, so callbacks that never await can still start out of
    order. Stock asyncio starts tasks FIFO and never does this; trio, whose run queue
    order is randomised, can. Shows that the twin's workaround relies on asyncio."""
    tmcp.gate_progress()
    await progress_after_result_twin(env)


async def progress_after_result_legacy_twin(env: tf.Env) -> None:
    """The ordered-consumer workaround through ``Client(server, mode="legacy")``."""
    events: list[str] = []
    send, receive = anyio.create_memory_object_stream[float](10)

    async def on_progress(progress: float, total: float | None, message: str | None) -> None:
        send.send_nowait(progress)

    async def consumer() -> None:
        async with receive:
            async for progress in receive:
                await _think()  # the UI update
                events.append(f"progress {progress:g}")

    async with anyio.create_task_group() as tg:
        tg.start_soon(consumer)
        async with Client(_progress_server(), mode="legacy") as client:
            await client.call_tool("work", {}, progress_callback=on_progress)
        send.close()
    events.append("returned")
    want = ["progress 1", "progress 2", "progress 3", "returned"]
    env.invariant(events == want, f"events {events}")
