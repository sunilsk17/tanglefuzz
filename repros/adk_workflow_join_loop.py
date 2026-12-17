"""Stock Google ADK 2.16.1, no tanglefuzz: a Workflow ``JoinNode`` in a loop mixes two
iterations (adk-python#8011, open). Run: ``uv run python repros/adk_workflow_join_loop.py``.

``x`` fans out to ``slow_a`` and ``b``, which both feed ``join``. ``b`` restarts the loop
once. Iteration 1's ``slow_a`` finishes after the restart, so the join fires with
``a<iter1>`` and ``b<iter2>``, and iteration 2's ``slow_a`` then waits for a ``b`` that
never comes.

Exits 1 if the bug reproduces and 0 if it does not (fixed).
"""

from __future__ import annotations

import asyncio
from typing import Any

from google.adk import Event
from google.adk.runners import InMemoryRunner
from google.adk.workflow import START, JoinNode, Workflow
from google.genai import types

iteration = 0
outs: list[Any] = []


def x() -> str:
    global iteration
    iteration += 1
    return f"iter{iteration}"


async def slow_a(node_input: str) -> str:
    await asyncio.sleep(0.2)
    return f"a<{node_input}>"


def b(node_input: str) -> Event:
    route = "retry" if node_input == "iter1" else "go"
    return Event(output=f"b<{node_input}>", route=route)  # type: ignore[call-arg]


def out(node_input: Any) -> None:
    outs.append(node_input)


async def main() -> int:
    join = JoinNode(name="join")
    edges: list[Any] = [
        (START, x),
        (x, slow_a, join),
        (x, b),
        (b, {"retry": x, "go": join}),
        (join, out),
    ]
    root: Any = Workflow(name="wf", edges=edges)
    runner = InMemoryRunner(root, app_name="app")
    session = await runner.session_service.create_session(app_name="app", user_id="u")
    message = types.Content(role="user", parts=[types.Part(text="go")])
    async for _ in runner.run_async(user_id="u", session_id=session.id, new_message=message):
        pass
    print(f"join delivered {outs}")
    print("expected      [{'b': 'b<iter2>', 'slow_a': 'a<iter2>'}]")
    return 0 if outs == [{"b": "b<iter2>", "slow_a": "a<iter2>"}] else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
