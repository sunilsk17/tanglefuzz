"""tanglefuzz: controlled interleaving exploration for multi-agent LLM frameworks.

See docs/SCOPE.md for the design.
"""

from tanglefuzz import checkers
from tanglefuzz._version import __version__
from tanglefuzz.checkers import Violation
from tanglefuzz.controller import (
    Controller,
    Deadlock,
    ScheduleDiverged,
    StepLimitExceeded,
    TangleLoop,
    current,
    gate,
    transaction,
)
from tanglefuzz.events import Event, GateKind, History, Op, OpType
from tanglefuzz.explore import Env, Report, ScheduleResult, explore, replay, run_schedule
from tanglefuzz.objects import SharedState
from tanglefuzz.strategies import (
    PCT,
    POS,
    Fifo,
    RandomWalk,
    Replay,
    Strategy,
    make_strategy,
)

__all__ = [
    "PCT",
    "POS",
    "Controller",
    "Deadlock",
    "Env",
    "Event",
    "Fifo",
    "GateKind",
    "History",
    "Op",
    "OpType",
    "RandomWalk",
    "Replay",
    "Report",
    "ScheduleDiverged",
    "ScheduleResult",
    "SharedState",
    "StepLimitExceeded",
    "Strategy",
    "TangleLoop",
    "Violation",
    "__version__",
    "checkers",
    "current",
    "explore",
    "gate",
    "make_strategy",
    "replay",
    "run_schedule",
    "transaction",
]
