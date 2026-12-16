"""CrewAI Flow programs (thread mode: plain ``def`` programs)."""

from __future__ import annotations

import os
import tempfile
import time
from typing import Any

from crewai.flow.flow import Flow, and_, listen, or_, start
from crewai.flow.persistence import persist
from crewai.flow.persistence.sqlite import SQLiteFlowPersistence
from pydantic import BaseModel

import tanglefuzz as tf
from tanglefuzz.adapters import crewai as tcr  # noqa: F401  (installs the run patches)


def parallel_listeners(env: tf.Env) -> None:
    """C1: two sync listeners of one method do ``state["n"] += 1`` on worker threads."""

    class Counter(Flow):  # type: ignore[type-arg]
        @start()
        def begin(self) -> None:
            self.state["n"] = 0

        @listen(begin)
        def left(self) -> None:
            self.state["n"] = self.state["n"] + 1

        @listen(begin)
        def right(self) -> None:
            self.state["n"] = self.state["n"] + 1

    flow = Counter()
    flow.kickoff()
    env.invariant(flow.state["n"] == 2, f"n={flow.state['n']}")


def or_and_listeners(env: tf.Env) -> None:
    """C2 (twin): ``or_`` fires once and ``and_`` once, whatever the completion order."""
    fired: dict[str, int] = {}

    class Join(Flow):  # type: ignore[type-arg]
        @start()
        def begin(self) -> str:
            return "go"

        @listen(begin)
        def left(self) -> str:
            return "l"

        @listen(begin)
        def right(self) -> str:
            return "r"

        @listen(or_(left, right))
        def first(self) -> None:
            fired["or"] = fired.get("or", 0) + 1

        @listen(and_(left, right))
        def both(self) -> None:
            fired["and"] = fired.get("and", 0) + 1

    Join().kickoff()
    env.invariant(fired == {"or": 1, "and": 1}, f"fired {fired}")


class _Halves(BaseModel):
    id: str = "flow"
    left: str = ""
    right: str = ""


def persisted_listeners(env: tf.Env) -> None:
    """C3 (twin): with ``@persist``, the saved state holds both listeners' fields."""
    backend: Any = SQLiteFlowPersistence(os.path.join(tempfile.mkdtemp(), "flow.db"))

    @persist(backend)
    class Halves(Flow[_Halves]):
        @start()
        def begin(self) -> None:
            pass

        @listen(begin)
        def left_half(self) -> None:
            self.state.left = "L"

        @listen(begin)
        def right_half(self) -> None:
            self.state.right = "R"

    flow = Halves()
    flow.kickoff()
    saved = backend.load_state(flow.state.id) or {}
    memory = {"left": flow.state.left, "right": flow.state.right}
    disk = {key: saved.get(key) for key in memory}
    env.invariant(memory == {"left": "L", "right": "R"}, f"in memory {memory}")
    env.invariant(disk == memory, f"persisted {disk}, in memory {memory}")


def async_tasks_same_agent(env: tf.Env) -> None:
    """C4 (#7332): two ``async_execution`` tasks on one agent, then a task that uses
    both. The agent's single executor refuses the second concurrent invocation."""
    from crewai import Agent, Crew, Task
    from crewai.llms.base_llm import BaseLLM

    class Scripted(BaseLLM):
        def call(self, messages: Any, *args: Any, **kwargs: Any) -> str:
            tf.gate_sync(tf.GateKind.LLM_DELIVER)
            return "Thought: I now know the final answer\nFinal Answer: done"

    writer = Agent(role="writer", goal="write", backstory="b", llm=Scripted(model="scripted"))
    first = Task(description="draft A", expected_output="text", agent=writer, async_execution=True)
    second = Task(description="draft B", expected_output="text", agent=writer, async_execution=True)
    merge = Task(description="merge", expected_output="text", agent=writer, context=[first, second])
    Crew(agents=[writer], tasks=[first, second, merge]).kickoff()


def failed_async_task_leaves_sibling(env: tf.Env) -> None:
    """#8667: sync ``kickoff()`` with two ``async_execution`` tasks on different agents.
    Task A fails, so ``kickoff()`` raises; task B's thread is never told, and its
    callback still fires after the caller has seen the failure."""
    from crewai import Agent, Crew, Task
    from crewai.llms.base_llm import BaseLLM

    log: list[str] = []

    class Boom(BaseLLM):
        def call(self, messages: Any, *args: Any, **kwargs: Any) -> str:
            tf.gate_sync(tf.GateKind.LLM_DELIVER)
            raise RuntimeError("task A exploded")

    class Scripted(BaseLLM):
        def call(self, messages: Any, *args: Any, **kwargs: Any) -> str:
            tf.gate_sync(tf.GateKind.LLM_DELIVER)
            return "Thought: I now know the final answer\nFinal Answer: done"

    def b_done(output: Any) -> None:
        log.append("B callback")

    a = Agent(role="a", goal="g", backstory="b", llm=Boom(model="s"), max_retry_limit=0)
    b = Agent(role="b", goal="g", backstory="b", llm=Scripted(model="s"))
    task_a = Task(description="A", expected_output="t", agent=a, async_execution=True)
    task_b = Task(
        description="B", expected_output="t", agent=b, async_execution=True, callback=b_done
    )
    task_c = Task(description="C", expected_output="t", agent=b)
    try:
        Crew(agents=[a, b], tasks=[task_a, task_b, task_c]).kickoff()
        log.append("kickoff returned")
    except RuntimeError:
        log.append("kickoff raised")
    time.sleep(1)  # lets any thread still running finish (virtual time when controlled)
    if "kickoff raised" in log and "B callback" in log:
        env.invariant(
            log.index("B callback") < log.index("kickoff raised"),
            f"after kickoff failed, sibling task B still finished: {log}",
        )
