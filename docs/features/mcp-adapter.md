# MCP Python SDK adapter

`src/tanglefuzz/adapters/mcp.py` puts the Model Context Protocol Python SDK
([modelcontextprotocol/python-sdk](https://github.com/modelcontextprotocol/python-sdk),
PyPI `mcp`) under schedule control. Client and server run in one process: over the SDK's
in-memory transport, over a raw JSON-RPC peer for ids the SDK client refuses to send, or
over Streamable HTTP served through an in-process ASGI transport (`httpx2.ASGITransport`,
no sockets). Programs: `tests/adapters/mcp_programs.py`; tests:
`tests/adapters/test_mcp.py`; benchmark entries: the `# --- MCP ---` section of
`bench/registry.py`.

Versions: `mcp` 2.3.0 (latest release, 2026-10-02; pinned in the `frameworks` group,
`tanglefuzz[mcp]` extra), anyio 4.16.0. The 1.x line was checked separately with
mcp 1.30.0 (latest 1.x, 2026-09-07). Upstream issue states are from the GitHub search API
on 2026-12-16. CrewAI 1.15.52 requires `mcp<2`, so the `mcp` extra and `all` are declared
as conflicting with the CrewAI environment in `pyproject.toml`.

## Results

| Issue | What | 2.3.0 | Program / repro | How it shows up |
|---|---|---|---|---|
| [#3747](https://github.com/modelcontextprotocol/python-sdk/issues/3747) (closed 2026-12-14, after 2.3.0) | Progress callbacks run as unawaited tasks: out of order and after `call_tool()` returns | **Reproduced** (schedule-dependent: 0/50 FIFO; POS finds it in 58% of schedules) | `progress_after_result`, twin `progress_after_result_twin`; `repros/mcp_protocol_races.py` | `events ['progress 1', 'progress 3', 'returned', 'progress 2']`. Stock repro (sleeps in the callback): `['returned', 'progress 3', 'progress 2', 'progress 1']`. Twin: the callback does not await, it hands updates to one ordered consumer drained after `call_tool` returns; clean. |
| [#3807](https://github.com/modelcontextprotocol/python-sdk/issues/3807) (closed 2026-12-11, after 2.3.0) | `notifications/cancelled` for `"7"` cancels a concurrent request `7` | **Reproduced** (deterministic) | `cancel_hits_other_id`, twin `cancel_hits_other_id_twin`; `repros/mcp_protocol_races.py` | `cancel-wrong-target: server: cancel for mcp:'7' cancelled mcp:7`; `7` never answers, `"7"` does. Cause: `JSONRPCDispatcher._in_flight` is keyed by `coerce_request_id`. The SDK client refuses to have `"7"` and `7` in flight at once, so the program uses a raw peer (as a non-Python client would). Twin: ids `"seven"` and `7`; clean. |
| [#2655](https://github.com/modelcontextprotocol/python-sdk/issues/2655) (open; reported on 1.27.1) | Streamable HTTP: a reused request id overwrites the first request's response slot | **Reproduced** (FIFO always; POS 75% of schedules) | `reused_id_over_http`, twin `reused_id_over_http_twin`; `repros/mcp_protocol_races.py` | `streamable_http.py` still does `self._request_streams[str(message.id)] = ...` unconditionally. Two outcomes: the first caller gets nothing (`caller 'first' got []`), or a caller gets the *other* request's result (`caller 'first' got ['second']`). Reusing an id is a client protocol violation; the server neither rejects nor logs it. Over the in-memory transport (no HTTP) a reused id does not lose a request: both are answered, though a cancel then hits only the newer one. Twin: ids 5 and 6; clean. |
| [#2416](https://github.com/modelcontextprotocol/python-sdk/issues/2416) (open; reported on 1.27.0) | `notifications/cancelled` racing handler completion: `AssertionError: Request already responded to` kills the server | **Fixed in 2.x** (the v1 `RequestResponder` is gone). **Reproduced on 1.30.0** (latest 1.x, deterministic) | 2.x: `cancel_races_completion` (clean); 1.x: `repros/mcp_v1_cancel_race.py` | 2.x: 90 schedules (POS, PCT, random): the cancel lands before the request, during the handler, after the handler returned but before the answer is written (the `tool.commit` gate), and after the answer; the server always answers the follow-up call. Coverage was measured: 7 of 180 POS/PCT/random schedules hit the post-return window. The 2.x dispatcher drops the request from `_in_flight` before it can yield, so a late cancel is ignored. 1.30.0: the client sends the cancel and releases the handler in the same loop tick; anyio does not interrupt a task whose await already completed, so the handler returns into `respond()` after `cancel()` set `_completed`, the assertion escapes the server's task group and the server stops (the next ping cannot be sent). Run with `uv run --no-project --with mcp==1.30.0 python repros/mcp_v1_cancel_race.py`. |
| CVE-2026-25536 / [GHSA-345p-7cg4-v4c7](https://osv.dev/vulnerability/GHSA-345p-7cg4-v4c7) (TypeScript SDK 1.10.0–1.25.3) | A server or transport instance shared across clients sends mid-request messages to the wrong client | **Not reproducible in the Python SDK's normal sharing patterns** | `shared_server_isolation`, `shared_http_manager_isolation` (both clean) | One `MCPServer` serving two in-memory clients at once, and one stateless Streamable HTTP session manager serving two clients that both use request id 1 (the collision behind CVE-2026-111770). Each tool call sends a progress notification mid-request. 60 POS/PCT schedules each: every message reached only its own client. Python builds a `JSONRPCDispatcher` and `ServerRunner` per connection, and mid-request messages go through the request's own dispatch context, so there is no shared "current transport" reference. Not tested: one `StreamableHTTPServerTransport` reused by hand for several clients (unsupported use; the session manager does not do it). The log path was dropped from the program: `ctx.info` is deprecated (SEP-2577) and the client receives nothing without a log level set. |
| — | Parallel `tools/call` on one session read-modify-write server state | Detected as designed | `parallel_tool_counter`, twin `parallel_tool_counter_twin` | `G-single` lost update and `visits=1`; each request runs as its own server task. User-code behaviour; the twin holds an `anyio.Lock` and is clean. |

All failing schedules replay deterministically. Facts above that come from the issue
texts were cross-checked against the installed source.

## Benchmark

`PYTHONPATH=. uv run python -m bench.evaluate --only mcp --seeds 5 --schedules 50`
(found rate / mean schedules to first find / per-schedule hit rate):

| entry | fifo | random | pct-d2 | pct-d3 | pos | twin FP |
|---|---|---|---|---|---|---|
| mcp-progress-after-result | 0% / - / 0% | 100% / 3.4 / 37% | 100% / 3.0 / 40% | 100% / 4.0 / 34% | 100% / 2.0 / 58% | 0% |
| mcp-cancel-other-id | 100% / 1.0 / 100% | 100% / 1.0 / 100% | 100% / 1.0 / 100% | 100% / 1.0 / 100% | 100% / 1.0 / 100% | 0% |
| mcp-reused-id-http | 100% / 1.0 / 100% | 100% / 1.2 / 97% | 100% / 1.8 / 67% | 100% / 1.0 / 80% | 100% / 1.6 / 75% | 0% |
| mcp-tool-counter | 100% / 1.0 / 100% | 100% / 2.6 / 48% | 100% / 5.2 / 6% | 100% / 4.2 / 13% | 100% / 2.8 / 24% | 0% |

Twins: 0 false positives in 1000 schedules per strategy.

## Hook points

A runtime patch (`register_runtime_patch`) is active only while a schedule runs and is
removed afterwards (tested). Gate keys are `mcp:<repr(request id)>`, so `7` and `"7"`
stay distinct.

- `JSONRPCDispatcher._write`: `route` gate, `op="send"`, before every outbound JSON-RPC
  message (requests, responses, errors, notifications), on both client and server.
- `JSONRPCDispatcher._dispatch`: `route` gate, `op="deliver"`, before the read loop routes
  an inbound message. Progress notifications are keyed by their progress token (the
  request id), cancellations by the id they name.
- `JSONRPCDispatcher.run`: labels each connection end `client`, `server`, `client#2`, ...
  (anything not driven by `mcp.client` counts as a server). The label is in each gate's
  `side` detail and prefixes tool call ids after the first server connection.
- `JSONRPCDispatcher._dispatch_notification`: records an `mcp.cancel` history op with the
  id named and the request actually cancelled; checker `tmcp.cancel_targets` reports
  `cancel-wrong-target`.
- `ServerRunner._on_request` for `tools/call`: `tool_start` and a `tool.start` gate before
  the handler, `tool_commit` (ok, failed, `isError`, or indeterminate when cancelled) and
  a `tool.commit` gate after it returns and before the dispatcher writes the answer. This
  is the window a late cancel races.
- `RawPeer` / `raw_connection(server)`: a client end that writes JSON-RPC messages as given
  (behind a `route` send gate) and collects everything the server sends.

## anyio on the controlled loop

anyio's asyncio backend runs unchanged on `TangleLoop`: task groups create ordinary
asyncio tasks (named by the loop), memory streams and events park on futures, and
`move_on_after` uses loop timers, so it follows virtual time. A task blocked on a memory
stream is not runnable and not at a gate; the controller simply waits for the gate that
unblocks it. A cancelled anyio scope re-delivers cancellation with `call_soon` until its
tasks leave it; tasks parked at a gate are cancelled at once, so this has not caused a
livelock in any run. Two things needed handling:

- sse_starlette starts a module-level task that polls for a uvicorn shutdown every 0.5 s,
  forever. On virtual time the controller always has a timer to jump to, so a schedule
  whose main task is blocked never ends, and each jump is also a real 0.5 s select
  timeout. The patch keeps the watcher from starting (no uvicorn runs in process).
- `mcp.server.streamable_http_manager` imports `uuid4` by name, which escapes
  tanglefuzz's seeded `uuid.uuid4`; the patch routes it through the seeded one.

## Limitations

- Progress callbacks are not gated by default (see "Progress-delivery gates"): a callback
  is reorderable only at its own awaits, as on stock asyncio. `tmcp.gate_progress()`
  models trio-like start order and is opt-in per schedule.
- Delivery on one in-memory or stdio connection is FIFO per direction, as on the real
  transports. The gates reorder the senders (concurrent writers) and the receiving side's
  handling, not messages inside one stream. Streamable HTTP POSTs are independent requests;
  the programs add a gate before each POST to model network latency.
- 2.x only: the `JSONRPCDispatcher` path and the in-process `DirectDispatcher`
  (`Client(server)`) are hooked; 1.x (`BaseSession`, `RequestResponder`) has no adapter:
  #2416 on 1.30.0 is shown by a stock repro only. On the direct path the send gate's key
  is `mcp:<method>` (the request id is assigned by the receiving side), and cancellation
  is an anyio scope cancel through the direct await, so `mcp.cancel` is not recorded.
- The streamable HTTP programs drive the ASGI app directly; the SDK's own
  `streamable_http_client` (with resumption, `Last-Event-ID`, GET streams) is not covered,
  nor are OAuth refresh races (#2847) or the session-group issues (#3490).
- Scripted, in-process only: no stdio subprocess and no real network.

## The high-level client: `Client(server)`

mcp 2.3.0 documents `Client(server)` (`mcp.client.Client`) as the in-process client for
testing; `create_connected_server_and_client_session` no longer exists in 2.3.0 (searched
the installed package). `Client(server)` has two paths:

- `mode="auto"` (the default): a `DirectDispatcher` pair. No streams, no JSON-RPC
  framing, no initialize handshake; `send_raw_request` awaits the server's
  `ServerRunner.on_request` directly, through `modern_on_request` and `serve_one`.
- `mode="legacy"`: `InMemoryTransport` and the `JSONRPCDispatcher`, which was already
  hooked.

The runtime patch now also covers the direct path: `DirectDispatcher.run` labels both ends
(`client`, `server`, ...), `send_raw_request` and `notify` pass a `route` send gate,
each inbound request passes a `route` deliver gate keyed `mcp:<request id>` (in the
`ServerRunner._on_request` wrapper, when the transport kind is `direct`), and the
`tool.start`/`tool.commit` gates and `tool` history apply unchanged.
`_DirectDispatchContext` carries the server connection's label, so tool call ids are
prefixed after the first connection as on the JSON-RPC path.

| Program | Path | Result |
|---|---|---|
| `parallel_tool_counter_direct`, twin `parallel_tool_counter_direct_twin` | `Client(server)` | Lost update reproduces (G-single + invariant); twin clean. Stock: `repros/mcp_client_paths.py` (`visits=1`). |
| `progress_after_result_legacy`, twin `progress_after_result_legacy_twin` | `Client(server, mode="legacy")` | #3747 reproduces; twin clean. Stock: `['returned', 'progress 3', 'progress 2', 'progress 1']`. |
| `progress_in_order_direct` | `Client(server)` | #3747 does **not** apply: `_DirectDispatchContext.progress` awaits the callback inline inside the server handler, so callbacks run in order and before `call_tool` returns (clean in every schedule; also with progress gates on). |

Benchmark (`--only mcp-tool-counter-client`, `--only mcp-progress-legacy`, 5 seeds x 50
schedules):

| entry | fifo | random | pct-d2 | pct-d3 | pos | twin FP |
|---|---|---|---|---|---|---|
| mcp-tool-counter-client | 100% / 1.0 / 100% | 100% / 2.6 / 46% | 80% / 5.5 / 8% | 100% / 5.6 / 13% | 100% / 7.6 / 19% | 0% |
| mcp-progress-legacy-client | 0% / - / 0% | 100% / 2.6 / 39% | 100% / 2.6 / 41% | 100% / 4.0 / 28% | 100% / 2.6 / 58% | 0% |

Twins: 0 false positives in 250 schedules per strategy.

## Progress-delivery gates

`tmcp.gate_progress()` (call it at the start of a program; it holds for that schedule)
adds a `route` gate with `op="progress"`, key `mcp:<request id>`, before every progress
callback delivery:

- JSON-RPC path: `_shielded_progress` is wrapped while `_dispatch_notification` handles a
  `notifications/progress`, so each spawned callback task parks before its first line.
- Direct path: `_DirectDispatchContext.progress` parks before awaiting the callback.

What it changes: on the JSON-RPC path callbacks can *start* in any order, even callbacks
that never await. Stock asyncio starts tasks FIFO and cannot do that; trio (randomised run
queue) can. It is therefore off by default, and the existing twin, whose callback hands
updates to an ordered consumer without awaiting, stays a valid twin.
`progress_handoff_any_start_order` (the twin with gates on) fails (POS 23/50, random
22/50): the hand-off workaround is asyncio-only. With gates on, #3747's program is found
a bit more often (POS 34/50 vs 29/50, random 30/50 vs 19/50). On the direct path the
gate adds a scheduling point inside the server handler and changes nothing observable for
#3747 (still in order).
