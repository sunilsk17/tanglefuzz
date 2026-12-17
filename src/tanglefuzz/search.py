"""Smarter schedule search: effect-aware partial-order reduction and coverage feedback.

* :class:`DPOR` (``dpor``) is a stateless depth-first explorer with Source-DPOR
  backtracking (Abdulla et al., POPL 2014) and sleep sets (Godefroid 1996). It runs one
  schedule per call of :func:`tanglefuzz.explore`, replaying a prefix of an earlier
  schedule and branching at the deepest open choice, and it skips schedules that only
  reorder independent steps. ``dfs`` is the same explorer without reduction: plain
  exhaustive enumeration, the baseline that ``dpor`` must beat.
* :class:`Cover` (``cover``) is coverage-guided, in the style of RFF (Wolff et al.,
  ASPLOS 2024): schedules that produce a new reads-from pair or a new ordered pair of
  conflicting gate events are saved, and later schedules mutate a saved one, usually by
  replaying its prefix up to a race and then reversing that race.
* :func:`schedule_coverage` computes the coverage of one schedule; :class:`Coverage`
  accumulates it across an exploration (``Report.coverage``).

Footprints and independence
---------------------------
A scheduling step is the release of one parked event plus everything that runs until
the program is quiescent again. Its footprint is the union of

* the gate footprint: ``state.read k`` reads ``k``; ``state.write k`` and
  ``persist.write k`` write ``k``; ``tool.start``/``tool.commit`` write their key and
  the shared tool world (tools act on the same outside world, and the A6 checker
  observes their order, so two tools never commute); every other kind, and every gate
  without a key (``llm.deliver``, ``route``, ``thread.run``, ``sync.block``, ``crash``),
  touches everything (``DPOR(local_llm=True)``: an ``llm.deliver`` gate touches nothing
  by itself, which is sound only if model steps record all their shared effects);
* the recorded footprint: the reads, writes, tool and persistence ops the step recorded
  in the history (adapters record reads and writes between gates);
* a step that cancels or disables another pending event touches everything.

Two steps are independent when neither touches everything, and neither writes a key
the other reads or writes. Reads of the same key commute; different keys commute.

The reduction is sound relative to this model. It is not sound for effects that a step
has outside it: unrecorded Python side effects in a step whose gate has a key, the
real-time order between transactions on different keys that ``stale_reads`` uses, and a
cancel that disables nothing in the explored run (its target had already finished) but
would in another order. See docs/features/search.md.
"""

from __future__ import annotations

import random
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

from tanglefuzz.events import Event, GateKind, History, Op
from tanglefuzz.strategies import POS, ScheduleDiverged, Strategy

TOOLS = "<tools>"
PERSIST = "<persist>"

_READS = frozenset({GateKind.STATE_READ})
_WRITES = frozenset({GateKind.STATE_WRITE, GateKind.PERSIST_WRITE})
_TOOLS = frozenset({GateKind.TOOL_START, GateKind.TOOL_COMMIT})


@dataclass(frozen=True, slots=True)
class Footprint:
    """The shared objects a step reads and writes; ``everything`` is the top element."""

    reads: frozenset[str] = frozenset()
    writes: frozenset[str] = frozenset()
    everything: bool = False

    def conflicts(self, other: Footprint) -> bool:
        if self.everything or other.everything:
            return True
        return bool(
            self.writes & other.writes or self.writes & other.reads or self.reads & other.writes
        )

    def __or__(self, other: Footprint) -> Footprint:
        if self.everything or other.everything:
            return EVERYTHING
        return Footprint(self.reads | other.reads, self.writes | other.writes)


EVERYTHING = Footprint(everything=True)
NOTHING = Footprint()


def gate_footprint(event: Event) -> Footprint:
    """What a gate event announces it will touch (see the module docstring)."""
    if event.key is None:
        return EVERYTHING
    if event.kind in _READS:
        return Footprint(reads=frozenset({event.key}))
    if event.kind in _WRITES:
        return Footprint(writes=frozenset({event.key}))
    if event.kind in _TOOLS:
        return Footprint(writes=frozenset({event.key, TOOLS}))
    return EVERYTHING


def ops_footprint(ops: Iterable[Op]) -> Footprint:
    """What a run of recorded history ops touched."""
    reads: set[str] = set()
    writes: set[str] = set()
    for op in ops:
        if op.f == "read" and op.key is not None:
            reads.add(op.key)
        elif op.f in ("write", "write-issue") and op.key is not None:
            writes.add(op.key)
        elif op.f == "tool":
            writes.add(TOOLS)
        elif op.f == "persist":
            writes.add(PERSIST)
    if not reads and not writes:
        return NOTHING
    return Footprint(frozenset(reads), frozenset(writes))


def independent(a: Event, b: Event) -> bool:
    """True if two pending events commute by their gate footprints alone."""
    return a.task != b.task and not gate_footprint(a).conflicts(gate_footprint(b))


# ---------------------------------------------------------------------------
# Coverage

Site = tuple[str, str, str | None]  # (task, gate kind, key)


@dataclass
class Coverage:
    """Reads-from pairs ``(reader task, key, writer task)`` (writer ``init`` for the
    initial value) and ordered pairs of conflicting gate events ``(first, second)``,
    each identified by task, kind and key."""

    reads_from: set[tuple[str, str, str]] = field(default_factory=set)
    races: set[tuple[Site, Site]] = field(default_factory=set)

    def merge(self, other: Coverage) -> tuple[int, int]:
        """Add ``other``; return how many reads-from pairs and races were new."""
        new_rf = len(other.reads_from - self.reads_from)
        new_races = len(other.races - self.races)
        self.reads_from |= other.reads_from
        self.races |= other.races
        return new_rf, new_races

    def counts(self) -> dict[str, int]:
        return {"reads_from": len(self.reads_from), "races": len(self.races)}

    def __str__(self) -> str:
        return f"{len(self.reads_from)} reads-from pairs, {len(self.races)} ordered races"


def _site(event: Event) -> Site:
    return (event.task, event.kind.value, event.key)


def schedule_coverage(trace: Sequence[Event], history: History) -> Coverage:
    """The coverage of one schedule."""
    writer: dict[str, str] = {}
    for op in history:
        if op.f == "write" and op.write_id is not None:
            writer[op.write_id] = op.process
    rf: set[tuple[str, str, str]] = set()
    for op in history:
        if op.f == "read" and op.key is not None:
            src = "init" if op.write_id is None else writer.get(op.write_id, op.write_id)
            rf.add((op.process, op.key, src))
    races = {
        (_site(a), _site(b))
        for i, a in enumerate(trace)
        for b in trace[i + 1 :]
        if a.conflicts_with(b)
    }
    return Coverage(rf, races)


# ---------------------------------------------------------------------------
# DPOR


@dataclass
class _Node:
    """One scheduling point on the current DFS path."""

    enabled: list[int]
    sleep: dict[int, Footprint]
    rank: dict[int, int]  # the order in which events are tried here (seeded)
    backtrack: set[int] = field(default_factory=set)
    done: dict[int, Footprint] = field(default_factory=dict)  # explored: observed footprint
    chosen: int = -1


class DPOR(Strategy):
    """Stateless DFS over schedules with Source-DPOR and sleep sets (``reduce=True``),
    or plain exhaustive enumeration (``reduce=False``, registered as ``dfs``).

    The seed of the first schedule of an exploration (``explore(seed=...)``) fixes a
    random order in which the events at each fresh scheduling point are tried, and
    which backtrack candidate is added first (``shuffle=False``: oldest event first,
    the order before seeding). Every order explores the same equivalence classes, so
    soundness does not depend on the seed; only which schedule comes first does. The
    same seed always gives the same sequence of schedules. It keeps its tree across the
    schedules of one :func:`~tanglefuzz.explore` call and sets :attr:`exhausted` once
    every non-equivalent schedule has run; ``explore`` then stops early.

    ``local_llm=True`` treats an ``llm.deliver`` gate as touching only what its step
    records (its observed reads, writes, tool and persistence ops) instead of
    everything. This is sound only if the program records every shared effect a model
    step has (see docs/features/search.md).
    A run whose every enabled event is asleep is redundant (sleep-set blocked): it is
    finished with the oldest event at each step, still counts as a schedule, and is
    counted in :attr:`blocked_runs`.
    """

    name = "dpor"

    def __init__(self, reduce: bool = True, shuffle: bool = True, local_llm: bool = False) -> None:
        super().__init__()
        self.reduce = reduce
        self.shuffle = shuffle
        self.local_llm = local_llm
        self.name = "dpor" if reduce else "dfs"
        self._controller: Any = None
        self.begin()

    # lifecycle ---------------------------------------------------------------
    def begin(self) -> None:
        self._path: list[_Node] = []
        self._replay = -1  # steps 0..replay follow path[k].chosen
        self._exhausted = False
        self._running = False
        self.runs = 0
        self.blocked_runs = 0
        self._order: random.Random | None = None  # seeded by the first reset
        self._new_run()

    def _new_run(self) -> None:
        self._events: list[Event] = []
        self._enabled_at: list[set[int]] = []
        self._marks: list[int] = []
        self._fps: list[Footprint] = []
        self._enabler: list[int] = []
        self._appeared: dict[int, int] = {}
        self._blocked_at: int | None = None
        self._diverged = False

    def attach(self, controller: Any) -> None:
        self._controller = controller

    def reset(self, seed: int) -> None:
        self._finish()
        super().reset(seed)
        if self._order is None:
            self._order = random.Random(f"dpor:{seed}")
        self._new_run()
        self._running = not self._exhausted

    def observe(self, steps: int) -> None:
        self._finish()

    @property
    def exhausted(self) -> bool:
        self._finish()
        return self._exhausted

    # choosing ----------------------------------------------------------------
    def _history_len(self) -> int:
        history = getattr(self._controller, "history", None)
        return len(history) if history is not None else 0

    def _choose(self, enabled: list[Event]) -> Event:
        if not self._running:
            return enabled[0]
        k = self.step
        ids = [e.id for e in enabled]
        idset = set(ids)
        if k > 0:
            self._close_step(k - 1, idset)
        for i in ids:
            if k == 0 or i not in self._enabled_at[k - 1]:
                self._appeared[i] = k
        self._enabled_at.append(idset)
        self._marks.append(self._history_len())
        by_id = {e.id: e for e in enabled}
        if self._blocked_at is not None:
            chosen = enabled[0]
        elif k <= self._replay:
            wanted = self._path[k].chosen
            if wanted not in by_id:
                self._diverged = True
                raise ScheduleDiverged(f"step {k}: event {wanted} is not enabled (enabled: {ids})")
            chosen = by_id[wanted]
        else:
            sleep = self._child_sleep(k - 1, idset) if k > 0 else {}
            awake = [i for i in ids if i not in sleep]
            if not awake:
                self._blocked_at = k
                chosen = enabled[0]
            else:
                rank = self._rank(ids)
                awake.sort(key=rank.__getitem__)
                node = _Node(ids, sleep, rank, chosen=awake[0])
                node.backtrack = {awake[0]} if self.reduce else set(awake)
                self._path.append(node)
                chosen = by_id[awake[0]]
        self._events.append(chosen)
        self._enabler.append(self._appeared[chosen.id] - 1)
        return chosen

    def _rank(self, ids: list[int]) -> dict[int, int]:
        """The order in which this node tries its events: seeded, or oldest first."""
        order = list(ids)
        if self.shuffle and self._order is not None:
            self._order.shuffle(order)
        return {i: n for n, i in enumerate(order)}

    def _gate_footprint(self, event: Event) -> Footprint:
        if self.local_llm and event.kind is GateKind.LLM_DELIVER:
            return NOTHING  # only what the step records (opt-in, see the class docstring)
        return gate_footprint(event)

    def _close_step(self, k: int, next_enabled: set[int]) -> None:
        """Record the observed footprint of step ``k`` once it has run."""
        history = getattr(self._controller, "history", None)
        end = self._history_len()
        ops = [history[i] for i in range(self._marks[k], end)] if history is not None else []
        event = self._events[k]
        fp = self._gate_footprint(event) | ops_footprint(ops)
        if (self._enabled_at[k] - {event.id}) - next_enabled:
            fp = EVERYTHING  # it disabled (cancelled) another pending event
        self._fps.append(fp)
        if k < len(self._path) and (self._blocked_at is None or k < self._blocked_at):
            self._path[k].done[event.id] = fp

    def _child_sleep(self, k: int, next_enabled: set[int]) -> dict[int, Footprint]:
        if not self.reduce:
            return {}
        parent = self._path[k]
        fp_t = self._fps[k]
        inherited = {**parent.sleep, **{i: f for i, f in parent.done.items() if i != parent.chosen}}
        return {i: f for i, f in inherited.items() if i in next_enabled and not f.conflicts(fp_t)}

    # between schedules ---------------------------------------------------------
    def _finish(self) -> None:
        if not self._running:
            return
        self._running = False
        self.runs += 1
        if self._events and len(self._fps) < len(self._events):
            # The run is over: events still pending after its last step never ran, so
            # that step disabled them (as ``_analyze_races`` assumes too).
            self._close_step(len(self._events) - 1, set())
        if self._blocked_at is not None:
            self.blocked_runs += 1
        if self._diverged:
            node = self._path[min(self._replay, len(self._path) - 1)]
            node.done.setdefault(node.chosen, EVERYTHING)
        elif self.reduce:
            self._analyze_races()
        self._select_next()

    def _analyze_races(self) -> None:
        m = len(self._events) if self._blocked_at is None else self._blocked_at
        m = min(m, len(self._path), len(self._fps))
        events, fps, enabler = self._events, self._fps, self._enabler
        hb = [0] * m  # hb[j]: bitset of the steps that happen before step j
        for j in range(m):
            dep = [
                i for i in range(j) if events[i].task == events[j].task or fps[i].conflicts(fps[j])
            ]
            preds = set(dep)
            if enabler[j] >= 0:
                preds.add(enabler[j])
            reach = 0
            for p in preds:
                reach |= hb[p] | (1 << p)
            hb[j] = reach
            # A step that disables (cancels) pending events races with each of them, but
            # the cancelled event never runs, so no later step can reveal the race: try
            # every such event at this point too (Flanagan & Godefroid's disabling rule).
            after = self._enabled_at[j + 1] if j + 1 < len(self._enabled_at) else set()
            node = self._path[j]
            for x in (self._enabled_at[j] - {events[j].id}) - after:
                if x not in node.sleep:
                    node.backtrack.add(x)
            for i in dep:
                if events[i].task == events[j].task or i == enabler[j]:
                    continue
                if any(p > i and (hb[p] >> i) & 1 for p in preds):
                    continue  # ordered through another step: not a direct race
                self._add_backtrack(i, j, hb)

    def _add_backtrack(self, i: int, j: int, hb: list[int]) -> None:
        """Source-DPOR: make sure some initial of ``notdep(i) . j`` is explored at i."""
        node = self._path[i]
        enabled = set(node.enabled)
        seen = 0
        initials: list[int] = []
        for k in [*(k for k in range(i + 1, j) if not (hb[k] >> i) & 1), j]:
            if not hb[k] & seen:
                initials.append(self._events[k].id)
            seen |= 1 << k
        candidates = [x for x in initials if x in enabled]
        if any(x in node.backtrack or x in node.sleep for x in candidates):
            return
        if candidates:
            node.backtrack.add(min(candidates, key=node.rank.__getitem__))
        else:  # no initial was enabled here (thread mode): be conservative
            node.backtrack |= enabled - node.sleep.keys()

    def _select_next(self) -> None:
        for d in range(len(self._path) - 1, -1, -1):
            node = self._path[d]
            todo = sorted(
                (x for x in node.backtrack if x not in node.done and x not in node.sleep),
                key=node.rank.__getitem__,
            )
            if todo:
                node.chosen = todo[0]
                del self._path[d + 1 :]
                self._replay = d
                return
        self._path = []
        self._replay = -1
        self._exhausted = True


# ---------------------------------------------------------------------------
# Coverage-guided search


@dataclass
class _Seed:
    choices: list[int]
    trace: list[Event]
    races: list[tuple[int, int]]
    energy: int


class Cover(POS):
    """Coverage-guided search (RFF style). Starts as POS; every schedule with a new
    reads-from pair or a new ordered race is saved to a corpus. With probability
    ``1 - explore_prob`` a schedule mutates a saved one, picked with weight equal to the
    coverage it added: either replay its prefix up to one of its races ``(i, j)`` and
    then hold back the task of step ``i`` until the task of step ``j`` has done its
    conflicting step (reversing the race), or replay a random prefix and take a
    different event at the next step. The rest of the schedule is POS.

    Needs :meth:`feedback`, which :func:`~tanglefuzz.explore` calls; without it the
    strategy is plain POS."""

    name = "cover"

    def __init__(self, explore_prob: float = 0.2, corpus_size: int = 64) -> None:
        super().__init__()
        if not 0.0 <= explore_prob <= 1.0:
            raise ValueError("explore_prob must be in [0, 1]")
        self.explore_prob = explore_prob
        self.corpus_size = corpus_size
        self.begin()

    def begin(self) -> None:
        self.corpus: list[_Seed] = []
        self.seen = Coverage()
        self._plan()

    def _plan(self) -> None:
        self._prefix: list[int] = []
        self._flip: int | None = None
        self._delay: str | None = None
        self._target: tuple[str, str | None] | None = None
        self.mutated = False

    def reset(self, seed: int) -> None:
        super().reset(seed)
        self._plan()
        if not self.corpus or self.rng.random() < self.explore_prob:
            return
        parent = self.rng.choices(self.corpus, weights=[s.energy for s in self.corpus])[0]
        self.mutated = True
        if parent.races and self.rng.random() < 0.75:
            i, j = self.rng.choice(parent.races)
            self._prefix = parent.choices[:i]
            self._delay = parent.trace[i].task
            self._target = (parent.trace[j].task, parent.trace[j].key)
        elif parent.choices:
            k = self.rng.randrange(len(parent.choices))
            self._prefix = parent.choices[:k]
            self._flip = parent.choices[k]

    def _choose(self, enabled: list[Event]) -> Event:
        if self.step < len(self._prefix):
            wanted = self._prefix[self.step]
            for event in enabled:
                if event.id == wanted:
                    return event
            self._prefix = []  # the parent's prefix no longer applies: go on freely
        if self._flip is not None:
            others = [e for e in enabled if e.id != self._flip]
            self._flip = None
            if others:
                return self.rng.choice(others)
        if self._delay is not None:
            others = [e for e in enabled if e.task != self._delay]
            if others:
                chosen = super()._choose(others)
                if (chosen.task, chosen.key) == self._target:
                    self._delay = None
                return chosen
            self._delay = None
        return super()._choose(enabled)

    def feedback(self, trace: Sequence[Event], history: History) -> None:
        new_rf, new_races = self.seen.merge(schedule_coverage(trace, history))
        if not (new_rf or new_races) or not trace:
            return
        races = [
            (i, j)
            for i, a in enumerate(trace)
            for j in range(i + 1, len(trace))
            if a.conflicts_with(trace[j])
        ]
        self.corpus.append(_Seed([e.id for e in trace], list(trace), races, 2 * new_rf + new_races))
        if len(self.corpus) > self.corpus_size:
            weakest = min(range(len(self.corpus)), key=lambda n: self.corpus[n].energy)
            del self.corpus[weakest]


STRATEGIES: dict[str, Any] = {
    "dpor": DPOR,
    "dfs": lambda **options: DPOR(reduce=False, **options),
    "cover": Cover,
}
