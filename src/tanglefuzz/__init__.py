"""tanglefuzz: controlled interleaving exploration for multi-agent LLM frameworks.

See docs/DESIGN.md for the design.
"""

from tanglefuzz import checkers
from tanglefuzz._version import __version__
from tanglefuzz.checkers import Violation
from tanglefuzz.controller import (
    Controller,
    ControllerBase,
    Deadlock,
    StepLimitExceeded,
    TangleLoop,
    current,
    gate,
    gate_sync,
    only_gates,
    session,
    tenant,
    transaction,
)
from tanglefuzz.events import Event, GateKind, History, Op, OpType
from tanglefuzz.explore import Env, Report, ScheduleResult, explore, replay, run_schedule
from tanglefuzz.objects import Budget, SharedState
from tanglefuzz.predict import PredictionReport, predict
from tanglefuzz.search import DPOR, Cover, Coverage
from tanglefuzz.serial import OutcomeOracle, Serial, unit
from tanglefuzz.strategies import (
    PCT,
    POS,
    Fifo,
    RandomWalk,
    Replay,
    ScheduleDiverged,
    Strategy,
    make_strategy,
)
from tanglefuzz.threads import BlockedOutsideControl, ThreadController

__all__ = [
    "DPOR",
    "PCT",
    "POS",
    "BlockedOutsideControl",
    "Budget",
    "Controller",
    "ControllerBase",
    "Cover",
    "Coverage",
    "Deadlock",
    "Env",
    "Event",
    "Fifo",
    "GateKind",
    "History",
    "Op",
    "OpType",
    "OutcomeOracle",
    "PredictionReport",
    "RandomWalk",
    "Replay",
    "Report",
    "ScheduleDiverged",
    "ScheduleResult",
    "Serial",
    "SharedState",
    "StepLimitExceeded",
    "Strategy",
    "TangleLoop",
    "ThreadController",
    "Violation",
    "__version__",
    "checkers",
    "current",
    "explore",
    "gate",
    "gate_sync",
    "make_strategy",
    "only_gates",
    "predict",
    "replay",
    "run_schedule",
    "session",
    "tenant",
    "transaction",
    "unit",
]
