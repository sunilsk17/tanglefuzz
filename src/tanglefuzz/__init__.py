"""tanglefuzz: controlled interleaving exploration for multi-agent LLM frameworks.

See docs/SCOPE.md for the design. This package is at milestone 0: the event model and
the scheduling strategies exist; the controller, adapters and checkers do not yet.
"""

from tanglefuzz._version import __version__
from tanglefuzz.events import Event, GateKind, History, Op, OpType
from tanglefuzz.strategies import (
    PCT,
    POS,
    Fifo,
    RandomWalk,
    Strategy,
    make_strategy,
)

__all__ = [
    "PCT",
    "POS",
    "Event",
    "Fifo",
    "GateKind",
    "History",
    "Op",
    "OpType",
    "RandomWalk",
    "Strategy",
    "__version__",
    "make_strategy",
]
