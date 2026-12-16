"""Predict-then-confirm: race prediction from one observed run, confirmed by replay.

:func:`observe` runs a program once (FIFO by default) and records, besides the trace and
the history, which events were enabled at each scheduling step, where each step's ops
start in the history, and which tasks had finished. :func:`happens_before` builds a
happens-before (HB) relation over the steps of that run, and :func:`predict_races` lists
pairs of conflicting steps of different tasks that HB leaves unordered: races that the
observed run happened to order one way. :func:`confirm` re-runs the program with each
race reversed (:class:`Reverse`) and classifies the candidate. :func:`predict` does all
three. See docs/features/predict.md.

The happens-before relation
---------------------------
Steps are the scheduling steps of the observed run: step ``k`` releases ``trace[k]`` and
owns the history ops recorded until step ``k + 1`` is chosen (the step's footprint is
:func:`~tanglefuzz.search.gate_footprint` of its event joined with
:func:`~tanglefuzz.search.ops_footprint` of those ops, as in ``dpor``). ``i`` happens
before ``j`` when a chain of these edges leads from ``i`` to ``j``:

* **program order**: two steps of the same task;
* **enabled by**: an event first offered at step ``k`` happens after step ``k - 1``
  (whatever step ``k - 1`` ran created or woke it: a spawn, a ``set()`` on an
  ``asyncio.Event``, a queue ``put``, a lock release in thread mode, a finished task);
* **join (inferred)**: in asyncio mode, if a task ``P`` was parked outside any gate
  while a descendant task ``P.n`` finished, the next step of ``P`` happens after the
  step during which ``P.n`` finished (``gather``/``await task`` wake the parent on the
  last child only, so "enabled by" alone would see one child of a join).

Conflicting steps are *not* HB edges (as in WCP and other predictive analyses, the
reversal of a conflict is exactly what is predicted). The relation is simpler than WCP
or M2: there is no lock-semantics reasoning, no reads-from closure and no check that the
reordered trace is feasible. It may order steps that could run the other way (the
"enabled by" edge charges every wakeup to the step just before it, even a timer or an
unrelated callback) and it may leave steps unordered that cannot be reversed (ungated
futures, a value the second step only gets because the first one wrote it). The first
kind misses races; the second costs a replay that ends ``infeasible``. Every reported
race is confirmed by an actual run, so no unconfirmed prediction is ever presented as
a bug.

Candidates
----------
A candidate is a pair ``(i, j)``, ``i < j``, of steps of different tasks that conflict
under the footprint model and are HB-unordered, or a step ``i`` that made a pending
event ``x`` disappear (a cancel), with ``x`` never run. Its reason is

* ``tool-order``: both steps act on the tool world;
* ``persist-order``: both steps touch persisted history;
* ``ww-conflict`` / ``rw-conflict``: a key both write / one writes and the other reads;
* ``unkeyed``: one step's gate has no key (``llm.deliver``, ``route``, ``crash``...):
  the footprint model makes it conflict with everything;
* ``disable``: step ``i`` cancelled or disabled event ``x``. Each such pair gives two
  candidates: run ``x`` and then the cancel, or (``follow``) run ``x`` and as much of
  its task as possible before the cancel.

Candidates with the same (task, kind, key) sites and reason are deduplicated (the
closest pair is kept) and confirmed in order: precise conflicts first, then disables,
then unkeyed ones; closer pairs first.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from tanglefuzz.checkers import DEFAULT_CHECKS, Checker
from tanglefuzz.events import Event, History
from tanglefuzz.explore import Program, ScheduleResult, run_schedule, target_name
from tanglefuzz.search import PERSIST, TOOLS, Footprint, gate_footprint, ops_footprint
from tanglefuzz.strategies import ScheduleDiverged, Strategy, make_strategy

REASONS = ("ww-conflict", "rw-conflict", "tool-order", "persist-order", "disable", "unkeyed")
_RANK = {
    "ww-conflict": 0,
    "rw-conflict": 0,
    "tool-order": 0,
    "persist-order": 0,
    "disable": 1,
    "unkeyed": 2,
}

HARMFUL = "confirmed-harmful"
BENIGN = "confirmed-benign"
INFEASIBLE = "infeasible"


# ---------------------------------------------------------------------------
# Observation


@dataclass
class Observation:
    """One observed run with the causal information prediction needs.

    ``enabled[k]`` holds the ids offered at step ``k``; ``marks[k]`` is the history
    length when step ``k`` was chosen (so step ``k`` owns ops ``marks[k]`` up to
    ``marks[k + 1]``); ``finished[k]`` holds the names of tasks already done when step
    ``k`` was chosen (asyncio mode only, else empty). Without ``enabled`` and ``marks``
    (a schedule loaded from a file), only program order and gate footprints are used.
    """

    result: ScheduleResult
    enabled: list[frozenset[int]] = field(default_factory=list)
    marks: list[int] = field(default_factory=list)
    finished: list[frozenset[str]] = field(default_factory=list)
    events: dict[int, Event] = field(default_factory=dict)  # every event offered

    @property
    def trace(self) -> list[Event]:
        return self.result.trace

    @property
    def history(self) -> History:
        return self.result.history

    @classmethod
    def from_result(cls, result: ScheduleResult) -> Observation:
        """An observation without step boundaries (degraded: see the class doc)."""
        return cls(result)

    def step_ops_range(self, k: int) -> tuple[int, int]:
        if not self.marks:
            return 0, 0
        end = self.marks[k + 1] if k + 1 < len(self.marks) else len(self.history)
        return self.marks[k], end

    def footprint(self, k: int) -> Footprint:
        start, end = self.step_ops_range(k)
        ops = [self.history[n] for n in range(start, end)]
        return gate_footprint(self.trace[k]) | ops_footprint(ops)

    def disabled_by(self, k: int) -> set[int]:
        """Events offered at step ``k`` (not chosen) that were gone at step ``k + 1``
        and never ran: step ``k`` cancelled or disabled them."""
        if not self.enabled or k + 1 > len(self.enabled):
            return set()
        after = self.enabled[k + 1] if k + 1 < len(self.enabled) else frozenset()
        ran = {e.id for e in self.trace}
        return set(self.enabled[k] - {self.trace[k].id} - after - ran)


class _Recorder(Strategy):
    """Wraps a strategy and records what :class:`Observation` needs."""

    def __init__(self, inner: Strategy) -> None:
        super().__init__()
        self.inner = inner
        self.name = inner.name
        self._controller: Any = None
        self.enabled: list[frozenset[int]] = []
        self.marks: list[int] = []
        self.finished: list[frozenset[str]] = []
        self.events: dict[int, Event] = {}

    def reset(self, seed: int) -> None:
        super().reset(seed)
        self.inner.reset(seed)
        self.enabled, self.marks, self.finished, self.events = [], [], [], {}

    def attach(self, controller: Any) -> None:
        self._controller = controller
        self.inner.attach(controller)

    def _choose(self, enabled: list[Event]) -> Event:
        self.enabled.append(frozenset(e.id for e in enabled))
        self.events.update((e.id, e) for e in enabled)
        history = getattr(self._controller, "history", None)
        self.marks.append(len(history) if history is not None else 0)
        loop = getattr(self._controller, "loop", None)
        done: frozenset[str] = frozenset()
        if loop is not None and hasattr(loop, "all_named"):
            done = frozenset(name for name, task in loop.all_named().items() if task.done())
        self.finished.append(done)
        return self.inner.choose(enabled)


def observe(
    program: Program,
    *,
    seed: int = 0,
    strategy: str | Strategy = "fifo",
    checks: Iterable[Checker] = DEFAULT_CHECKS,
    max_steps: int = 10_000,
    block_timeout: float = 10.0,
) -> Observation:
    """Run ``program`` once (FIFO by default) and record an :class:`Observation`."""
    inner = strategy if isinstance(strategy, Strategy) else make_strategy(strategy)
    recorder = _Recorder(inner)
    result = run_schedule(
        program,
        recorder,
        seed=seed,
        checks=checks,
        max_steps=max_steps,
        block_timeout=block_timeout,
    )
    return Observation(result, recorder.enabled, recorder.marks, recorder.finished, recorder.events)


# ---------------------------------------------------------------------------
# Happens-before


@dataclass
class HappensBefore:
    """``before[j]`` is a bitset of the steps that happen before step ``j``;
    ``edges[j]`` lists the direct edges into ``j`` as ``(i, label)``."""

    before: list[int]
    edges: list[list[tuple[int, str]]]

    def ordered(self, i: int, j: int) -> bool:
        """True if step ``i`` happens before step ``j``."""
        return bool((self.before[j] >> i) & 1)

    def concurrent(self, i: int, j: int) -> bool:
        return i != j and not self.ordered(i, j) and not self.ordered(j, i)

    def predecessors(self, j: int) -> list[int]:
        return [i for i in range(j) if self.ordered(i, j)]


def _same_or_sub(task: str, root: str) -> bool:
    return task == root or task.startswith(root + ".")


def _descends(child: str, parent: str) -> bool:
    return child.startswith(parent + ".") or (parent == "driver" and child == "main")


def happens_before(obs: Observation) -> HappensBefore:
    """The HB relation over the steps of ``obs`` (see the module docstring)."""
    trace = obs.trace
    n = len(trace)
    edges: list[list[tuple[int, str]]] = [[] for _ in range(n)]
    last: dict[str, int] = {}
    appeared: dict[int, int] = {}
    for k, ids in enumerate(obs.enabled[:n]):
        for x in ids:
            appeared.setdefault(x, k)
    # finished_at[name]: the step during which a task finished
    finished_at: dict[str, int] = {}
    for k in range(1, len(obs.finished)):
        for name in obs.finished[k] - obs.finished[k - 1]:
            finished_at.setdefault(name, k - 1)
    for j, event in enumerate(trace):
        prev = last.get(event.task)
        if prev is not None:
            edges[j].append((prev, "program-order"))
        first = appeared.get(event.id)
        if first is not None and first > 0 and first - 1 != prev:
            edges[j].append((first - 1, "enabled-by"))
        if first is not None and finished_at:
            lo = -1 if prev is None else prev
            for name, k in finished_at.items():
                if lo <= k < first - 1 and _descends(name, event.task):
                    edges[j].append((k, "join"))
        last[event.task] = j
    before = [0] * n
    for j in range(n):
        reach = 0
        for i, _ in edges[j]:
            reach |= before[i] | (1 << i)
        before[j] = reach
    return HappensBefore(before, edges)


# ---------------------------------------------------------------------------
# Candidates


@dataclass(frozen=True)
class Candidate:
    """A predicted race: ``first`` ran before ``second`` in the observed run (steps
    ``i`` and ``j``; ``j`` is None for a ``disable`` candidate, whose ``second`` never
    ran). With ``follow`` (``disable`` candidates only), the confirming run lets the
    cancelled work go as far as it can before the cancel; without it, the cancel is
    released right after ``second``."""

    i: int
    j: int | None
    first: Event
    second: Event
    reason: str
    follow: bool = False

    @property
    def distance(self) -> int:
        return 0 if self.j is None else self.j - self.i

    def describe(self) -> str:
        def show(e: Event) -> str:
            key = f" {e.key}" if e.key else ""
            return f"#{e.id} {e.task} {e.kind.value}{key}"

        where = f"steps {self.i},{self.j}" if self.j is not None else f"step {self.i}"
        more = ", follow" if self.follow else ""
        return f"{self.reason}: {show(self.first)} < {show(self.second)} ({where}{more})"


def _reason(fa: Footprint, fb: Footprint) -> str:
    if fa.everything or fb.everything:
        return "unkeyed"
    ww = fa.writes & fb.writes
    rw = (fa.writes & fb.reads) | (fa.reads & fb.writes)
    if TOOLS in ww:
        return "tool-order"
    if PERSIST in ww | rw:
        return "persist-order"
    return "ww-conflict" if ww else "rw-conflict"


def _site(e: Event) -> tuple[str, str, str | None]:
    return (e.task, e.kind.value, e.key)


def predict_races(
    obs: Observation, hb: HappensBefore | None = None, *, dedupe: bool = True
) -> list[Candidate]:
    """The race candidates of ``obs``, in the order they should be confirmed."""
    hb = hb or happens_before(obs)
    trace = obs.trace
    fps = [obs.footprint(k) for k in range(len(trace))]
    found: list[Candidate] = []
    for j in range(len(trace)):
        for i in range(j):
            a, b = trace[i], trace[j]
            if a.task == b.task or hb.ordered(i, j) or not fps[i].conflicts(fps[j]):
                continue
            found.append(Candidate(i, j, a, b, _reason(fps[i], fps[j])))
    for k in range(len(trace)):
        for x in sorted(obs.disabled_by(k)):
            if x in obs.events:
                for follow in (False, True):
                    found.append(Candidate(k, None, trace[k], obs.events[x], "disable", follow))
    found.sort(key=lambda c: (_RANK[c.reason], c.distance, c.i, c.follow))
    if not dedupe:
        return found
    seen: set[tuple[Any, ...]] = set()
    kept: list[Candidate] = []
    for c in found:
        sig = (_site(c.first), _site(c.second), c.reason, c.follow)
        if sig not in seen:
            seen.add(sig)
            kept.append(c)
    return kept


# ---------------------------------------------------------------------------
# Confirmation


class Reverse(Strategy):
    """Replay ``prefix`` (event ids), then hold event ``hold`` until the target has been
    released, preferring the target and then the ``helpers`` (events the target needs:
    its HB predecessors in the observed run), then any other event in FIFO order; then
    FIFO. The target is given either by id (``target_id``, an event already pending when
    the prefix ends) or as the ``ordinal``-th released event of task ``task``.

    With ``follow``, once the target ran, ``hold`` stays held while the target's task or
    one of its subtasks can run (at most ``patience`` steps): for a ``disable``
    candidate, the cancelled work then gets as far as it can before the cancel.

    ``realized`` tells whether the target ran while ``hold`` was still held; ``note``
    says why not."""

    name = "predict"

    def __init__(
        self,
        prefix: Sequence[int],
        hold: int,
        *,
        target_id: int | None = None,
        task: str | None = None,
        ordinal: int | None = None,
        kind: str | None = None,
        helpers: Sequence[tuple[str, int]] = (),
        patience: int = 50,
        follow: bool = False,
    ) -> None:
        super().__init__()
        self.prefix = list(prefix)
        self.hold = hold
        self.target_id = target_id
        self.task = task
        self.ordinal = ordinal
        self.kind = kind
        self.helpers = list(helpers)
        self.patience = patience
        self.follow = follow
        self._begin()

    def _begin(self) -> None:
        self.released: dict[str, int] = {}
        self.realized = False
        self.done = False
        self.note = ""
        self.detours = 0
        self._following: str | None = None

    def reset(self, seed: int) -> None:
        super().reset(seed)
        self._begin()

    def _ordinal_of(self, event: Event) -> int:
        return self.released.get(event.task, 0)

    def _pick(self, enabled: list[Event]) -> Event:
        if self.step < len(self.prefix):
            wanted = self.prefix[self.step]
            for event in enabled:
                if event.id == wanted:
                    return event
            raise ScheduleDiverged(f"step {self.step}: event {wanted} is not enabled")
        others = [e for e in enabled if e.id != self.hold]
        if self._following is not None:
            mine = [e for e in others if _same_or_sub(e.task, self._following)]
            self.detours += 1
            if mine and self.detours <= self.patience:
                return mine[0]
            self._following = None
        if self.done:
            return enabled[0]
        for e in others:
            if self.target_id is not None and e.id == self.target_id:
                return self._hit(e)
            if (
                self.target_id is None
                and e.task == self.task
                and self._ordinal_of(e) == self.ordinal
            ):
                if self.kind is not None and e.kind.value != self.kind:
                    return self._give_up(enabled, f"target is now {e.kind.value}")
                return self._hit(e)
        for task, ordinal in self.helpers:
            for e in others:
                if e.task == task and self._ordinal_of(e) == ordinal:
                    return e
        if not others:
            return self._give_up(enabled, "only the held event can run")
        self.detours += 1
        if self.detours > self.patience:
            return self._give_up(enabled, "target did not appear")
        return others[0]

    def _hit(self, event: Event) -> Event:
        self.realized = True
        self.done = True
        if self.follow:
            self._following = event.task
            self.detours = 0
        return event

    def _give_up(self, enabled: list[Event], why: str) -> Event:
        self.done = True
        self.note = why
        return enabled[0]

    def _choose(self, enabled: list[Event]) -> Event:
        chosen = self._pick(enabled)
        self.released[chosen.task] = self.released.get(chosen.task, 0) + 1
        return chosen


@dataclass
class Confirmation:
    """The outcome of replaying one candidate reversed."""

    candidate: Candidate
    verdict: str  # HARMFUL, BENIGN or INFEASIBLE
    result: ScheduleResult
    note: str = ""
    path: Path | None = None

    @property
    def kinds(self) -> list[str]:
        return sorted({v.kind for v in self.result.violations})


def _ordinals(trace: Sequence[Event]) -> list[int]:
    count: dict[str, int] = {}
    out = []
    for e in trace:
        out.append(count.get(e.task, 0))
        count[e.task] = out[-1] + 1
    return out


def reversal(obs: Observation, cand: Candidate, hb: HappensBefore | None = None) -> Reverse:
    """The :class:`Reverse` strategy that runs ``cand.second`` before ``cand.first``."""
    hb = hb or happens_before(obs)
    trace = obs.trace
    prefix = [e.id for e in trace[: cand.i]]
    if cand.j is None:
        return Reverse(prefix, cand.first.id, target_id=cand.second.id, follow=cand.follow)
    ords = _ordinals(trace)
    helpers = [
        (trace[k].task, ords[k])
        for k in range(cand.i + 1, cand.j)
        if hb.ordered(k, cand.j) and trace[k].task != cand.first.task
    ]
    return Reverse(
        prefix,
        cand.first.id,
        task=cand.second.task,
        ordinal=ords[cand.j],
        kind=cand.second.kind.value,
        helpers=helpers,
        patience=2 * (cand.j - cand.i) + 10,
    )


def confirm(
    program: Program,
    obs: Observation,
    cand: Candidate,
    *,
    hb: HappensBefore | None = None,
    checks: Iterable[Checker] = DEFAULT_CHECKS,
    max_steps: int = 10_000,
    block_timeout: float = 10.0,
) -> Confirmation:
    """Run ``program`` with ``cand`` reversed and classify it."""
    strategy = reversal(obs, cand, hb)
    result = run_schedule(
        program,
        strategy,
        seed=obs.result.seed,
        checks=checks,
        max_steps=max_steps,
        block_timeout=block_timeout,
    )
    result.target = obs.result.target
    result.options = {**obs.result.options, "predicted": cand.describe()}
    if result.error and result.error.startswith("ScheduleDiverged"):
        return Confirmation(cand, INFEASIBLE, result, "the observed prefix did not replay")
    if not strategy.realized:
        return Confirmation(cand, INFEASIBLE, result, strategy.note or "target never ran")
    verdict = HARMFUL if result.failed else BENIGN
    return Confirmation(cand, verdict, result)


# ---------------------------------------------------------------------------
# Report and entry point


@dataclass
class PredictionReport:
    """What :func:`predict` found: the observed run, its HB relation, the candidates
    and (unless ``confirm=False``) one confirmation per confirmed candidate, in order."""

    observation: Observation
    hb: HappensBefore
    candidates: list[Candidate]
    confirmations: list[Confirmation]

    @property
    def observed(self) -> ScheduleResult:
        return self.observation.result

    @property
    def harmful(self) -> list[Confirmation]:
        return [c for c in self.confirmations if c.verdict == HARMFUL]

    def counts(self) -> dict[str, int]:
        out = {"candidates": len(self.candidates), "replays": len(self.confirmations)}
        for verdict in (HARMFUL, BENIGN, INFEASIBLE):
            out[verdict] = sum(c.verdict == verdict for c in self.confirmations)
        return out

    def first_harmful(self, kinds: Iterable[str] | None = None) -> int | None:
        """1-based number of replays until the first harmful confirmation (with one of
        ``kinds`` if given), or None."""
        wanted = set(kinds) if kinds is not None else None
        for n, c in enumerate(self.confirmations, start=1):
            if c.verdict == HARMFUL and (wanted is None or wanted & set(c.kinds)):
                return n
        return None

    def save(self, out: str | Path) -> list[Path]:
        """Save every harmful schedule as ``out/predict-<seed>-<n>.json``."""
        paths = []
        for n, c in enumerate(self.harmful):
            c.path = c.result.save(Path(out) / f"predict-{c.result.seed}-{n}.json")
            paths.append(c.path)
        return paths

    def summary(self) -> str:
        counts = self.counts()
        observed = "fails" if self.observed.failed else "passes"
        return (
            f"predict: observed {self.observed.strategy} run {observed} "
            f"({len(self.observed.trace)} steps); {counts['candidates']} candidate(s), "
            f"{counts['replays']} replay(s): {counts[HARMFUL]} confirmed-harmful, "
            f"{counts[BENIGN]} confirmed-benign, {counts[INFEASIBLE]} infeasible"
        )

    def describe(self) -> str:
        lines = [self.summary()]
        for c in self.confirmations:
            kinds = f" [{', '.join(c.kinds)}]" if c.verdict == HARMFUL else ""
            note = f" ({c.note})" if c.note else ""
            saved = f" -> {c.path}" if c.path else ""
            lines.append(f"  {c.verdict:<18} {c.candidate.describe()}{kinds}{note}{saved}")
        return "\n".join(lines)


def predict(
    program: Program,
    *,
    seed: int = 0,
    checks: Iterable[Checker] = DEFAULT_CHECKS,
    strategy: str | Strategy = "fifo",
    confirm_candidates: bool = True,
    max_replays: int | None = None,
    stop_after: int | None = None,
    max_steps: int = 10_000,
    block_timeout: float = 10.0,
) -> PredictionReport:
    """Observe one run of ``program`` (FIFO, ``seed``), predict its races and confirm
    them by replay. ``max_replays`` bounds the confirmations; ``stop_after`` stops after
    that many confirmed-harmful candidates."""
    checks = tuple(checks)
    obs = observe(
        program,
        seed=seed,
        strategy=strategy,
        checks=checks,
        max_steps=max_steps,
        block_timeout=block_timeout,
    )
    if obs.result.target is None:
        obs.result.target = target_name(program)
    hb = happens_before(obs)
    candidates = predict_races(obs, hb)
    confirmations: list[Confirmation] = []
    if confirm_candidates:
        for cand in candidates:
            if max_replays is not None and len(confirmations) >= max_replays:
                break
            done = confirm(
                program,
                obs,
                cand,
                hb=hb,
                checks=checks,
                max_steps=max_steps,
                block_timeout=block_timeout,
            )
            confirmations.append(done)
            harmful = sum(c.verdict == HARMFUL for c in confirmations)
            if stop_after is not None and harmful >= stop_after:
                break
    return PredictionReport(obs, hb, candidates, confirmations)
