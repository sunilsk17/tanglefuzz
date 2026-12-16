"""Crash-injection check for LangGraph #8039.

With durability="sync", the checkpoint of step N+1 can reach the saver before
the pending writes of step N (reproduced by ``lg-sync-durability-order``).
This script asks whether that order can make recovery wrong.

Each schedule runs a fan-out/fan-in graph (a, b -> c -> d) once and records
every saver call in store order. Then, for every prefix of those calls, it
copies the prefix into a fresh saver (the "disk" after a crash) and resumes
the thread. A prefix with no checkpoint restarts from the input, as an
application would. The final state must list every node exactly once.

Usage: PYTHONPATH=. uv run python bench/crash_8039.py [--schedules 40]
"""

from __future__ import annotations

import argparse
import operator
import warnings
from collections.abc import Sequence
from typing import Annotated, Any

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from typing_extensions import TypedDict

import tanglefuzz as tf
from tanglefuzz.adapters import langgraph as tlg

EXPECTED = ["a", "b", "c", "d"]


class State(TypedDict, total=False):
    done: Annotated[list[str], operator.add]


def _node(name: str) -> Any:
    def body(state: State) -> State:
        return {"done": [name]}

    return body


def build(saver: BaseCheckpointSaver[Any]) -> Any:
    b = StateGraph(State)
    for name in EXPECTED:
        b.add_node(name, _node(name))
    b.add_edge(START, "a")
    b.add_edge(START, "b")
    b.add_edge("a", "c")
    b.add_edge("b", "c")
    b.add_edge("c", "d")
    b.add_edge("d", END)
    return b.compile(checkpointer=saver)


class Recording(InMemorySaver):
    """Logs every put and put_writes in the order they are stored."""

    def __init__(self, ops: list[tuple[str, tuple[Any, ...]]]) -> None:
        super().__init__()
        self.ops = ops

    def put(self, config: Any, checkpoint: Any, metadata: Any, new_versions: Any) -> Any:
        out = super().put(config, checkpoint, metadata, new_versions)
        self.ops.append(("put", (config, checkpoint, metadata, new_versions)))
        return out

    def put_writes(
        self, config: Any, writes: Sequence[tuple[str, Any]], task_id: str, task_path: str = ""
    ) -> None:
        super().put_writes(config, writes, task_id, task_path)
        self.ops.append(("writes", (config, writes, task_id, task_path)))


def program(env: tf.Env) -> None:
    ops: list[tuple[str, tuple[Any, ...]]] = []
    cfg: RunnableConfig = {"configurable": {"thread_id": "t"}}
    build(tlg.gate_checkpointer(Recording(ops))).invoke({"done": []}, cfg, durability="sync")
    bad: list[tuple[int, Any]] = []
    for k in range(1, len(ops)):
        disk = InMemorySaver()
        for kind, args in ops[:k]:
            if kind == "put":
                disk.put(*args)
            else:
                disk.put_writes(*args)
        resume: State | None = None if disk.get_tuple(cfg) else {"done": []}
        out = build(disk).invoke(resume, cfg, durability="sync")
        if sorted(out.get("done", [])) != EXPECTED:
            bad.append((k, out.get("done")))
    env.invariant(not bad, f"wrong state after a crash at op(s) {bad[:3]} of {len(ops)}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--schedules", type=int, default=40)
    args = parser.parse_args()
    warnings.simplefilter("ignore")
    for name in ("fifo", "random", "pos", "pct"):
        r = tf.explore(
            program, strategy=name, schedules=args.schedules, stop_after=None, block_timeout=5
        )
        first = r.failures[0].violations[0].message if r.failures else ""
        print(f"{name:7s} {len(r.failures)}/{args.schedules} schedules failed {first}", flush=True)


if __name__ == "__main__":
    main()
