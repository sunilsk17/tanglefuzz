"""CrewAI twin of tests/adapters/crew_programs.py:parallel_listeners."""

from __future__ import annotations

import threading

from crewai.flow.flow import Flow, listen, start

import tanglefuzz as tf
from tanglefuzz.adapters import crewai as tcr  # noqa: F401  (installs the run patches)


def parallel_listeners_twin(env: tf.Env) -> None:
    """The two listeners increment under a lock."""
    lock = threading.Lock()

    class Counter(Flow):  # type: ignore[type-arg]
        @start()
        def begin(self) -> None:
            self.state["n"] = 0

        @listen(begin)
        def left(self) -> None:
            with lock:
                self.state["n"] = self.state["n"] + 1

        @listen(begin)
        def right(self) -> None:
            with lock:
                self.state["n"] = self.state["n"] + 1

    flow = Counter()
    flow.kickoff()
    env.invariant(flow.state["n"] == 2, f"n={flow.state['n']}")
