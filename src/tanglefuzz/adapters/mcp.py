"""Model Context Protocol Python SDK adapter (``mcp`` 2.x).

Client and server run in one process, on tanglefuzz's event loop, over the SDK's
in-memory transport (``mcp.client._memory.InMemoryTransport`` or
``mcp.shared.memory.create_client_server_memory_streams``) or over Streamable HTTP
driven in process through an ASGI transport. The SDK uses anyio, whose asyncio backend
runs unchanged on the controlled loop.

While a schedule runs, a runtime patch puts the protocol boundary under control. Every
gate key is ``mcp:<request id>`` (``repr`` of the id, so ``7`` and ``"7"`` differ):

- ``JSONRPCDispatcher._write``: a ``route`` gate (``op="send"``) before each JSON-RPC
  message is written, so concurrent writers on one connection race.
- ``JSONRPCDispatcher._dispatch``: a ``route`` gate (``op="deliver"``) before the read
  loop routes each inbound message. Progress notifications are keyed by their progress
  token (the request id) and cancellations by the id they cancel.
- ``ServerRunner._on_request`` for ``tools/call``: ``tool_start`` plus a ``tool.start``
  gate before the handler runs, ``tool_commit`` plus a ``tool.commit`` gate after it
  returns and before the dispatcher writes the response (the window in which a late
  ``notifications/cancelled`` races the answer). The call id is the request id, prefixed
  with the server connection's label after the first connection (``server#2:1``).
- ``notifications/cancelled``: which in-flight request the dispatcher actually cancels is
  recorded (``mcp.cancel`` ops); :func:`cancel_targets` checks it hit exactly the id
  named.

The high-level in-process client, ``Client(server)`` (default ``mode="auto"``), does not
use JSON-RPC: it wires a ``DirectDispatcher`` pair whose requests call the server's
``ServerRunner`` directly. The same patch covers it: ``DirectDispatcher.run`` labels the
two ends, ``send_raw_request``/``notify`` get the ``route`` send gate, each inbound request
gets a ``route`` deliver gate keyed by its (synthesized) request id, and the tool gates sit
in ``ServerRunner._on_request`` as on the JSON-RPC path. ``Client(server, mode="legacy")``
goes through ``InMemoryTransport`` and the JSON-RPC dispatcher.

Progress callbacks: on the JSON-RPC path the SDK spawns each callback as its own task;
on the direct path the server handler awaits the callback inline. By default neither is
gated, so a callback is reorderable only at its own awaits, as on stock asyncio. With
:func:`gate_progress` (per schedule) every delivery parks first at a ``route`` gate
(``op="progress"``, key ``mcp:<request id>``). On the JSON-RPC path that lets callbacks
*start* in any order, which stock asyncio (FIFO task start) cannot do but trio (randomised
run queue) can; on the direct path it adds a point inside the server handler.
Logging from ``mcp``, ``httpx`` and ``httpx2`` is quieted, the Streamable HTTP
session manager's ``uuid4`` follows the seeded one, and sse_starlette's uvicorn
shutdown watcher (a task that polls every 0.5 s for as long as the loop runs) is not
started: on virtual time its timer would keep a blocked schedule from ever ending.

Requires ``mcp>=2.3``.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import random
import uuid
from collections.abc import Callable, Iterator, Mapping
from typing import Any

from tanglefuzz.adapters import missing_framework

try:
    import anyio
    from mcp.server import runner as _runner
    from mcp.server import streamable_http_manager as _shttp_manager
    from mcp.shared import direct_dispatcher as _dd
    from mcp.shared import jsonrpc_dispatcher as _jd
    from mcp.shared.dispatcher import coerce_request_id
    from mcp.shared.memory import create_client_server_memory_streams
    from mcp.shared.message import SessionMessage
    from mcp_types import (
        JSONRPCError,
        JSONRPCNotification,
        JSONRPCRequest,
        JSONRPCResponse,
    )
    from sse_starlette import sse as _sse
except ImportError as exc:  # pragma: no cover (depends on what is installed)
    raise missing_framework("the MCP Python SDK", "mcp", exc) from exc

from tanglefuzz.checkers import Violation
from tanglefuzz.controller import Clock, current, gate, register_runtime_patch
from tanglefuzz.events import GateKind, History, OpType

_LABELS = "mcp.labels"  # ctl.meta: per-side counters for connection labels
_PROGRESS = "mcp.progress_gates"  # ctl.meta: gate progress deliveries in this schedule
_LABEL_ATTR = "_tanglefuzz_label"
_QUIET = ("mcp", "httpx", "httpx2", "sse_starlette")


def key(request_id: Any) -> str:
    """The gate and history key of a request id (``mcp:7``, ``mcp:'7'``)."""
    return f"mcp:{request_id!r}"


def label(dispatcher: Any) -> str:
    """The connection label of a dispatcher: ``client``, ``server``, ``client#2``, ..."""
    return str(getattr(dispatcher, _LABEL_ATTR, "?"))


def set_label(dispatcher: Any, side: str) -> str:
    """Give ``dispatcher`` the next free label for ``side`` in this schedule."""
    ctl = current()
    counts: dict[str, int] = ctl.meta.setdefault(_LABELS, {}) if ctl is not None else {}
    counts[side] = counts.get(side, 0) + 1
    name = side if counts[side] == 1 else f"{side}#{counts[side]}"
    setattr(dispatcher, _LABEL_ATTR, name)
    return name


def gate_progress(enabled: bool = True) -> None:
    """Gate every progress-callback delivery in the current schedule (``route`` gate,
    ``op="progress"``, keyed by the request id). Off by default: on the JSON-RPC path it
    lets spawned callbacks start out of order, which stock asyncio never does (see the
    module docstring). No effect outside a schedule."""
    ctl = current()
    if ctl is not None:
        ctl.meta[_PROGRESS] = enabled


def _progress_gated() -> bool:
    ctl = current()
    return ctl is not None and bool(ctl.meta.get(_PROGRESS))


def _conn_label(dctx: Any) -> str:
    """The server connection label behind a dispatch context (unwrapping the SDK's
    delegating contexts)."""
    for _ in range(4):
        if dctx is None:
            break
        if hasattr(dctx, _LABEL_ATTR):
            return str(getattr(dctx, _LABEL_ATTR))
        dispatcher = getattr(dctx, "_dispatcher", None)
        if dispatcher is not None:
            return label(dispatcher)
        dctx = getattr(dctx, "_inner", None)
    return "?"


def _side_of(on_request: Any) -> str:
    module = getattr(on_request, "__module__", "") or ""
    return "client" if module.startswith("mcp.client") else "server"


def _describe(message: Any) -> tuple[str, Any, str]:
    """(kind, request id or token or None, method) of a JSON-RPC message."""
    if isinstance(message, JSONRPCRequest):
        return "request", message.id, message.method
    if isinstance(message, JSONRPCResponse):
        return "response", message.id, ""
    if isinstance(message, JSONRPCError):
        return "error", message.id, ""
    if isinstance(message, JSONRPCNotification):
        params = message.params or {}
        if message.method == "notifications/cancelled":
            return "notification", params.get("requestId"), message.method
        if message.method == "notifications/progress":
            return "notification", params.get("progressToken"), message.method
        return "notification", None, message.method
    return type(message).__name__, None, ""


def _gate_key(request_id: Any, method: str) -> str:
    return key(request_id) if request_id is not None else f"mcp:{method}"


@register_runtime_patch
@contextlib.contextmanager
def _protocol_gates(rng: random.Random, clock: Clock) -> Iterator[None]:
    dispatcher_cls = _jd.JSONRPCDispatcher
    runner_cls = _runner.ServerRunner
    real_run: Any = dispatcher_cls.run
    real_write: Any = dispatcher_cls._write
    real_dispatch: Any = dispatcher_cls._dispatch
    real_notification: Any = dispatcher_cls._dispatch_notification
    real_on_request: Any = runner_cls._on_request
    direct_cls = _dd.DirectDispatcher
    direct_ctx_cls = _dd._DirectDispatchContext
    real_direct_run: Any = direct_cls.run
    real_direct_send: Any = direct_cls.send_raw_request
    real_direct_notify: Any = direct_cls.notify
    real_make_context: Any = direct_cls._make_context
    real_direct_progress: Any = direct_ctx_cls.progress
    real_shielded: Any = _jd._shielded_progress
    progress_token: list[Any] = [None]  # set while _dispatch_notification runs (sync)
    loggers = [logging.getLogger(name) for name in _QUIET]
    levels = [lg.level for lg in loggers]

    async def run(self: Any, on_request: Any, on_notify: Any, *args: Any, **kwargs: Any) -> None:
        if not hasattr(self, _LABEL_ATTR):
            set_label(self, _side_of(on_request))
        await real_run(self, on_request, on_notify, *args, **kwargs)

    async def write(self: Any, message: Any, metadata: Any = None) -> None:
        kind, rid, method = _describe(message)
        await gate(
            GateKind.ROUTE,
            _gate_key(rid, method),
            op="send",
            side=label(self),
            msg=kind,
            method=method,
        )
        await real_write(self, message, metadata)

    async def dispatch(self: Any, item: Any, *args: Any) -> None:
        if isinstance(item, SessionMessage):
            kind, rid, method = _describe(item.message)
            await gate(
                GateKind.ROUTE,
                _gate_key(rid, method),
                op="deliver",
                side=label(self),
                msg=kind,
                method=method,
            )
        await real_dispatch(self, item, *args)

    def shielded_progress(fn: Any) -> Any:
        wrapped = real_shielded(fn)
        token = progress_token[0]
        if not _progress_gated():
            return wrapped

        async def gated(progress: float, total: float | None, message: str | None) -> None:
            await gate(GateKind.ROUTE, key(token), op="progress", progress=progress)
            await wrapped(progress, total, message)

        return gated

    def notification(self: Any, msg: Any, *args: Any) -> None:
        ctl = current()
        if msg.method == "notifications/progress":
            params = msg.params or {}
            progress_token[0] = params.get("progressToken")
        if ctl is not None and msg.method == "notifications/cancelled":
            rid = _jd.cancelled_request_id_from_params(msg.params)
            entry = self._in_flight.get(coerce_request_id(rid)) if rid is not None else None
            target = entry.dctx.request_id if entry is not None else None
            ctl.history.record(
                ctl.task_name(),
                OpType.OK,
                "mcp.cancel",
                key=key(rid),
                value={
                    "side": label(self),
                    "target": None if entry is None else key(target),
                },
            )
        try:
            real_notification(self, msg, *args)
        finally:
            progress_token[0] = None

    # --- DirectDispatcher: Client(server) in its default mode

    async def direct_run(self: Any, on_request: Any, on_notify: Any, *a: Any, **kw: Any) -> None:
        if not hasattr(self, _LABEL_ATTR):
            set_label(self, _side_of(on_request))
        await real_direct_run(self, on_request, on_notify, *a, **kw)

    async def direct_send(self: Any, method: str, params: Any, opts: Any = None) -> dict[str, Any]:
        rid = (opts or {}).get("request_id")
        await gate(
            GateKind.ROUTE,
            _gate_key(rid, method),
            op="send",
            side=label(self),
            msg="request",
            method=method,
        )
        result: dict[str, Any] = await real_direct_send(self, method, params, opts)
        return result

    async def direct_notify(self: Any, method: str, params: Any, opts: Any = None) -> None:
        await gate(
            GateKind.ROUTE,
            _gate_key(None, method),
            op="send",
            side=label(self),
            msg="notification",
            method=method,
        )
        await real_direct_notify(self, method, params, opts)

    def make_context(self: Any, *args: Any, **kwargs: Any) -> Any:
        dctx = real_make_context(self, *args, **kwargs)
        setattr(dctx, _LABEL_ATTR, label(self))
        return dctx

    async def direct_progress(
        self: Any, progress: float, total: float | None = None, message: str | None = None
    ) -> None:
        if self._on_progress is not None and _progress_gated():
            await gate(GateKind.ROUTE, key(self.request_id), op="progress", progress=progress)
        await real_direct_progress(self, progress, total, message)

    async def on_request(
        self: Any, dctx: Any, method: str, params: Mapping[str, Any] | None
    ) -> dict[str, Any]:
        ctl = current()
        conn = _conn_label(dctx)
        transport = getattr(dctx, "transport", None)
        if ctl is not None and getattr(transport, "kind", None) == _dd.DIRECT_TRANSPORT_KIND:
            # Client(server): the request arrives as a direct call (the JSON-RPC path has
            # its deliver gate in _dispatch)
            await gate(
                GateKind.ROUTE,
                key(dctx.request_id),
                op="deliver",
                side=conn,
                msg="request",
                method=method,
            )
        if method != "tools/call" or ctl is None:
            plain: dict[str, Any] = await real_on_request(self, dctx, method, params)
            return plain
        name = str((params or {}).get("name", "?"))
        rid = str(dctx.request_id)
        call_id = rid if conn in ("server", "?") else f"{conn}:{rid}"
        ctl.tool_start(call_id, name, request=key(dctx.request_id))
        await gate(GateKind.TOOL_START, f"tool:{name}", call_id=call_id)
        try:
            result: dict[str, Any] = await real_on_request(self, dctx, method, params)
        except asyncio.CancelledError:
            ctl.tool_commit(call_id, name, ok=None)
            raise
        except BaseException:
            ctl.tool_commit(call_id, name, ok=False)
            raise
        ctl.tool_commit(call_id, name, ok=not result.get("isError", False))
        # after the handler returned, before the dispatcher writes the answer
        await gate(GateKind.TOOL_COMMIT, f"tool:{name}", call_id=call_id)
        return result

    patches: list[tuple[Any, str, Any]] = [
        (dispatcher_cls, "run", run),
        (dispatcher_cls, "_write", write),
        (dispatcher_cls, "_dispatch", dispatch),
        (dispatcher_cls, "_dispatch_notification", notification),
        (runner_cls, "_on_request", on_request),
        (_jd, "_shielded_progress", shielded_progress),
        (direct_cls, "run", direct_run),
        (direct_cls, "send_raw_request", direct_send),
        (direct_cls, "notify", direct_notify),
        (direct_cls, "_make_context", make_context),
        (direct_ctx_cls, "progress", direct_progress),
        # the seeded uuid4, looked up per call (the module imported the name directly)
        (_shttp_manager, "uuid4", lambda: uuid.uuid4()),
        # sse_starlette polls for a uvicorn shutdown every 0.5 s forever; on virtual time
        # that timer never lets a blocked schedule end. There is no uvicorn in process.
        (_sse, "_ensure_watcher_started_on_this_loop", lambda: None),
    ]
    originals = [(owner, name, getattr(owner, name)) for owner, name, _ in patches]
    for owner, name, replacement in patches:
        setattr(owner, name, replacement)
    for lg in loggers:
        lg.setLevel(logging.CRITICAL)
    try:
        yield
    finally:
        for owner, name, original in originals:
            setattr(owner, name, original)
        for lg, level in zip(loggers, levels, strict=True):
            lg.setLevel(level)


# ---------------------------------------------------------------------------
# Checkers


def cancel_targets(history: History) -> list[Violation]:
    """A ``notifications/cancelled`` cancels exactly the request it names (same id, same
    JSON type) or nothing."""
    out: list[Violation] = []
    for op in history:
        if op.f != "mcp.cancel" or not isinstance(op.value, dict):
            continue
        target = op.value.get("target")
        if target is not None and target != op.key:
            out.append(
                Violation(
                    "cancel-wrong-target",
                    f"{op.value.get('side')}: cancel for {op.key} cancelled {target}",
                    (op.index,),
                )
            )
    return out


# ---------------------------------------------------------------------------
# A raw JSON-RPC peer, for what the SDK client refuses to send (reused or mixed-type ids)

INIT_PARAMS: dict[str, Any] = {
    "protocolVersion": "2025-06-18",
    "capabilities": {},
    "clientInfo": {"name": "tanglefuzz-raw", "version": "0"},
}


class RawPeer:
    """The client end of an in-memory connection that writes JSON-RPC messages as given
    and collects every message the server sends. Use it inside :func:`raw_connection`."""

    def __init__(self, read: Any, write: Any) -> None:
        self._read = read
        self._write = write
        self.received: list[Any] = []
        self._arrived = anyio.Event()

    async def send(self, message: Any) -> None:
        kind, rid, method = _describe(message)
        await gate(GateKind.ROUTE, _gate_key(rid, method), op="send", side="raw", msg=kind)
        await self._write.send(SessionMessage(message=message))

    async def request(self, request_id: Any, method: str, params: dict[str, Any]) -> None:
        await self.send(JSONRPCRequest(jsonrpc="2.0", id=request_id, method=method, params=params))

    async def call_tool(self, request_id: Any, name: str, arguments: dict[str, Any]) -> None:
        await self.request(request_id, "tools/call", {"name": name, "arguments": arguments})

    async def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        await self.send(JSONRPCNotification(jsonrpc="2.0", method=method, params=params))

    async def cancel(self, request_id: Any) -> None:
        await self.notify("notifications/cancelled", {"requestId": request_id})

    async def initialize(self) -> None:
        await self.request("init", "initialize", INIT_PARAMS)
        await self.wait_for(lambda: bool(self.answers("init")))
        await self.notify("notifications/initialized")

    def answers(self, request_id: Any) -> list[Any]:
        """Responses and errors for exactly this id (same JSON type)."""
        return [
            m
            for m in self.received
            if isinstance(m, JSONRPCResponse | JSONRPCError)
            and type(m.id) is type(request_id)
            and m.id == request_id
        ]

    async def wait_for(self, condition: Callable[[], bool]) -> None:
        while not condition():
            self._arrived = anyio.Event()
            await self._arrived.wait()

    async def _pump(self) -> None:
        async for item in self._read:
            if isinstance(item, SessionMessage):
                self.received.append(item.message)
                self._arrived.set()


@contextlib.asynccontextmanager
async def raw_connection(server: Any) -> Any:
    """Serve ``server`` (an ``MCPServer`` or a low-level ``Server``) on an in-memory
    stream pair and yield a :class:`RawPeer` for the client end. On exit the client end
    closes, so the server sees EOF and cancels what is still in flight."""
    low = getattr(server, "_lowlevel_server", server)
    async with create_client_server_memory_streams() as (client, srv):
        peer = RawPeer(*client)
        async with anyio.create_task_group() as tg:
            tg.start_soon(_serve, low, *srv)
            tg.start_soon(peer._pump)
            try:
                yield peer
            finally:
                await client[1].aclose()
                await srv[1].aclose()
                tg.cancel_scope.cancel()


async def _serve(low: Any, read: Any, write: Any) -> None:
    await low.run(read, write, low.create_initialization_options())
