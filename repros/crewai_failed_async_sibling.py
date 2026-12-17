"""Stock CrewAI 1.15.52, no tanglefuzz: with sync ``kickoff()``, a failed
``async_execution`` task leaves its sibling running (crewAI#8667, closed as not
planned). Run in the CrewAI environment::

    UV_PROJECT_ENVIRONMENT=.venv-crewai uv run --no-default-groups --group dev \\
        --group crewai python repros/crewai_failed_async_sibling.py

Task A's model raises, so ``kickoff()`` raises. Task B, on another agent, is never told:
its callback fires after the caller has already seen the failure.

Exits 1 if the bug reproduces and 0 if it does not (fixed).
"""

from __future__ import annotations

import os
import time
from typing import Any

os.environ.setdefault("CREWAI_DISABLE_TELEMETRY", "true")
os.environ.setdefault("OTEL_SDK_DISABLED", "true")

from crewai import Agent, Crew, Task
from crewai.llms.base_llm import BaseLLM

log: list[str] = []
t0 = time.monotonic()


class Boom(BaseLLM):
    def call(self, messages: Any, *args: Any, **kwargs: Any) -> str:
        raise RuntimeError("task A exploded")


class Slow(BaseLLM):
    def call(self, messages: Any, *args: Any, **kwargs: Any) -> str:
        time.sleep(0.5)
        return "Thought: I now know the final answer\nFinal Answer: done"


def b_done(output: Any) -> None:
    log.append(f"B callback at {time.monotonic() - t0:.2f}s")


def main() -> int:
    a = Agent(role="a", goal="g", backstory="b", llm=Boom(model="s"), max_retry_limit=0)
    b = Agent(role="b", goal="g", backstory="b", llm=Slow(model="s"))
    task_a = Task(description="A", expected_output="t", agent=a, async_execution=True)
    task_b = Task(
        description="B", expected_output="t", agent=b, async_execution=True, callback=b_done
    )
    task_c = Task(description="C", expected_output="t", agent=b)
    try:
        Crew(agents=[a, b], tasks=[task_a, task_b, task_c]).kickoff()
    except RuntimeError as exc:
        log.append(f"kickoff raised at {time.monotonic() - t0:.2f}s: {exc}")
    time.sleep(2)
    print(log)
    raised = next((i for i, line in enumerate(log) if "kickoff raised" in line), None)
    late = raised is not None and any("B callback" in line for line in log[raised + 1 :])
    return 1 if late else 0


if __name__ == "__main__":
    raise SystemExit(main())
