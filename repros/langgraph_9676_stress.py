"""Stock LangGraph, no tanglefuzz: a parallel node re-runs after a HITL resume.

Two parallel nodes and an ``interrupt`` share one superstep; the graph runs sync with
``durability="exit"`` and an in-memory checkpointer. Worker threads commit through
``PregelLoop.put_writes``, which rebuilds ``checkpoint_pending_writes`` without a lock.
When a pending write is lost, the resume runs that node a second time (#9676, #8115).

The race needs a thread switch inside ``put_writes``, so it is rare at the default GIL
switch interval. Usage: ``python repros/langgraph_9676_stress.py [runs] [switch_interval]``
(defaults 3000 and 1e-6). The rate depends on the machine: LangGraph 1.3.3 gave 34/3000
and 11/2000 at 1e-6, 0/3000 at 0.005. Exits 1 if any run re-ran a node. tanglefuzz
finds it on the first schedule: ``tests/adapters/lg_programs.py::hitl_parallel_exit``.
"""

from __future__ import annotations

import operator
import sys
from collections import Counter
from typing import Annotated, Any, TypedDict

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt


class State(TypedDict, total=False):
    done: Annotated[list[str], operator.add]
    answer: str


def run_once(thread_id: str) -> dict[str, int]:
    runs: Counter[str] = Counter()

    def node(name: str) -> Any:
        def body(state: State) -> dict[str, Any]:
            runs[name] += 1
            return {"done": [name]}

        return body

    def ask(state: State) -> dict[str, Any]:
        return {"answer": interrupt("approve?")}

    builder = StateGraph(State)
    for name in ("a", "b"):
        builder.add_node(name, node(name))
        builder.add_edge(START, name)
        builder.add_edge(name, END)
    builder.add_node("ask", ask)
    builder.add_edge(START, "ask")
    builder.add_edge("ask", END)
    graph: Any = builder.compile(checkpointer=InMemorySaver())
    config = {"configurable": {"thread_id": thread_id}}
    graph.invoke({}, config, durability="exit")
    graph.invoke(Command(resume="yes"), config, durability="exit")
    return dict(runs)


def main() -> int:
    runs = int(sys.argv[1]) if len(sys.argv) > 1 else 3000
    sys.setswitchinterval(float(sys.argv[2]) if len(sys.argv) > 2 else 1e-6)
    bad = Counter(
        str(sorted(r.items()))
        for r in (run_once(str(i)) for i in range(runs))
        if r != {"a": 1, "b": 1}
    )
    print(f"{sum(bad.values())}/{runs} runs re-ran a node: {dict(bad)}")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
