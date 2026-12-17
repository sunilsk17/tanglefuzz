# Concurrency mutation analysis

Code: `src/tanglefuzz/mutate.py` (operators, mutant loading), `bench/mutation.py` (the
evaluation). Tests: `tests/test_mutation.py`. Results: `bench/results/mutation.md` and
`bench/results/mutation.json`. The idea is mutation testing borrowed from
concurrent-program testing: seed faults that undo synchronization and count how many the
tester detects.

## What it measures

Mutation analysis seeds known faults and counts how many a tester finds ("kills"). Here
the faults are concurrency faults and the correct programs are the fixed twins of
AgentSCTBench. A twin is correct because it synchronizes somewhere: a lock, a per-key
state slot, one call at a time, a re-check, a shield. Each operator undoes one such
mechanism, so a mutant is a plausible way to reintroduce a bug class into a correct
program. The kill matrix says which checker family notices which kind of fault, and how
often only a hand-written user invariant does.

## Operators

All operators work on the stdlib `ast` (`ast.unparse`; no new dependency), one edit per
mutant. Only the twin function and the module-level functions it reaches by name are
mutated.

| operator | edit | name in the original proposal |
|---|---|---|
| `RemoveLock` | `async with lock:` / `with lock:` (any context expression mentioning a lock) -> its body | RemoveLock |
| `RemoveLockAndTxn` | the same, and also drop the `tf.transaction` blocks inside it | (new) |
| `SplitRMW` | insert a scheduling point after a read of shared state (or a guard that reads it) when a write follows in the block or its continuation; at the start of `if <reads>: <writes>`; or split one statement that reads and writes (`x = f(x)`, `await s.set(k, await s.get(k) + 1)`) into read, yield, write | WidenRMW |
| `AliasState` | collapse a key template onto one key (every `f"n:{name}"` in scope becomes `"n:"`, `("stats", who)` becomes `("stats", "shared")`), index a per-key dict with its first key (`d[k]`), or build a repeated `f()` once and share it | AliasState |
| `Parallelize` | two adjacent awaited calls, or a `for` loop whose body is one awaited call, -> `asyncio.gather` | ParallelizeTools |
| `DropGuard` | remove `if <membership or shared read>: return/continue`, or turn `if x not in seen: <write>` into `<write>` | DropIdempotencyKey |
| `ReorderCommitPersist` | move an effect (tool commit, result write, append) after the persist or done-signal statements that follow it | ReorderCommitPersist |
| `DropShield` | `asyncio.shield(x)` -> `x`; `shield=True` on a cancel scope -> `False` | (new) |
| `DropReducer` | `Annotated[T, reducer]` -> `T` | DropReducer |
| `DropTransaction` | **control**: drop a `tf.transaction` block only | |

The scheduling point that `SplitRMW` inserts is `await asyncio.sleep(0)` followed by a
`route` gate. On a stock loop it is the usual yield. Under tanglefuzz, `sleep(0)` alone
is not a scheduling point (the controller switches only at gates), so the gate is what
makes the race window visible. `route` gates touch everything in the dpor model, so dpor
never prunes around them.

An `ArrivalOrder` operator (from the original proposal) is not implemented: no twin sorts
fan-in results by key.
`DropReducer` is implemented and tested but applies to no twin, because the LangGraph
twins build their graphs in `tests/adapters/lg_programs.py`, outside the mutated scope.

**Loading.** A mutant is the whole module's source with one edit and a small prelude
(the yield helpers, `asyncio` under a private name, the alias helper). `Mutant.load()`
executes it as a new module named `<module>__mutantN` in the original package (so
relative and absolute imports resolve as they do for the original), registers it in
`sys.modules` (frameworks that resolve annotations through `sys.modules[fn.__module__]`
keep working) and in `linecache` (tracebacks and `inspect.getsource` show the mutant).
Each mutant records its operator, function, line, and the code before and after.

## Evaluation

For each mutant, `bench.mutation` runs one FIFO schedule (the stock asyncio order),
`--seeds` POS explorations of `--schedules` schedules, and one dpor exploration of up
to `--dpor-schedules` schedules (dpor ignores the seed). The checks are the entry's
(default checkers, plus A6 for entries whose tool calls are order-dependent; with A6 on
every twin, three framework twins whose parallel calls are order-independent fail their
baseline) and the outcome oracle. Before the mutants, the unmutated twin runs the same
exploration and must not fail; none does. Statuses:

- **killed**: some schedule has a violation. Its kinds map to checker families
  (serializability, stale-read, effect-ledger, tool-order, protocol, outcome, invariant,
  crash, liveness).
- **equivalent**: no violation and dpor exhausted the schedule space.
- **survived**: no violation, space not exhausted.
- **invalid**: the mutant does not load, or every schedule (FIFO included) raises the
  same program error (`NameError`, `TypeError`, `AttributeError`, import errors). A crash
  that depends on the schedule, or an `AssertionError`, counts as a kill.

Score = killed / (killed + survived); the raw score also counts equivalent mutants as
not killed. The defaults (3 x 50 POS, dpor up to 200) run all 122 mutants in about 50 s
with `--jobs 4`. `--only`, `--operators`, `--seeds`, `--schedules`, `--dpor-schedules`,
`--no-outcome` and `--list` narrow or inspect a run.

```sh
PYTHONPATH=. uv run python -m bench.mutation --jobs 4 \
    --json bench/results/mutation.json --markdown bench/results/mutation.md
```

## Results

From `bench/results/mutation.md` (16 Dec 2026). 37 twins; 31 have at least one mutant.
Skipped: 5 twins where no operator applies (`core-tenant-transport-leak`,
`lg-toolnode-order`, `oa-tool-order`, `maf-tool-order`, `adk-workflow-join-loop`) and
the CrewAI twin (CrewAI is not installed in the default environment).

100 mutants (without the control): **46 killed, 3 survived, 50 equivalent, 1 invalid**.
Score 94%, raw score 46%.

| operator | mutants | killed | survived | equivalent | invalid |
|---|---|---|---|---|---|
| RemoveLock | 20 | 17 | 0 | 3 | 0 |
| RemoveLockAndTxn | 13 | 10 | 0 | 3 | 0 |
| SplitRMW | 30 | 1 | 3 | 26 | 0 |
| AliasState | 12 | 9 | 0 | 2 | 1 |
| Parallelize | 10 | 3 | 0 | 7 | 0 |
| DropGuard | 5 | 4 | 0 | 1 | 0 |
| ReorderCommitPersist | 9 | 1 | 0 | 8 | 0 |
| DropShield | 1 | 1 | 0 | 0 | 0 |
| DropTransaction (control) | 22 | 0 | 2 | 20 | 0 |

Findings:

1. **The checkers see most lock removals.** Of 27 killed lock-removal mutants
   (`RemoveLock`, `RemoveLockAndTxn`), 26 are caught by a serializability anomaly
   (G-single, G2), and 19 by the outcome oracle. The one only a user invariant caught is
   the mem0 FAISS insert race, whose shared state (FAISS positions) is not instrumented.
2. **Removing the transaction annotations as well did not blind the checkers** on these
   twins: all 10 killed `RemoveLockAndTxn` mutants still show serializability anomalies
   (each twin's transactions coincide with one agent task's accesses).
3. **7 of 46 kills are invariant-only**: no built-in checker saw them. They are
   aliasing a per-key slot in ADK and Agent Framework state, sharing one Agent Framework
   workflow across runs, parallelizing a mem0 read with the updates it should follow,
   MCP progress reports sent in parallel, the mem0 FAISS lock removal, and the
   duplicate-memory dedup guard. These are where checkers are blind: state that is not instrumented (framework
   session state, FAISS) or faults that are wrong in every order.
4. **The control holds.** No `DropTransaction` mutant is killed (20 equivalent, 2 not
   exhausted), so the analysis has no false alarms from annotation changes.
5. **Most kills need no search.** 35 of 46 are killed by the single FIFO schedule (the
   stock order already exhibits the reintroduced race, or the fault is wrong in every
   order). The 11 that need search include read skew, the parallelized refund/cancel
   (A6), the early fan-in signal, both cancel-race mutants (protocol checker) and the
   FAISS swap. POS kills all 46, within 1.4 schedules on average; dpor kills 46 and
   exhausts the space for 84 of 100 mutants. Its one miss, the parallelized MCP progress
   reports, needs a deep reordering that dpor's depth-first order does not reach within
   200 schedules (POS: 125 of 150 schedules fail).
6. **`SplitRMW` mostly makes equivalent mutants** (26 of 30): the twins protect their
   read-modify-writes with locks, so a yield inside the critical section is harmless.
   It is the only operator that breaks `core-cancel-race`'s lock-free atomic check
   (killed by the protocol checker, `rpc-response-after-cancel`).

## Threats to validity

- **Equivalent and surviving mutants.** "Equivalent" means dpor exhausted the space
  *relative to its independence model*, which is not sound for unrecorded side effects
  in a step whose gate has a key (`docs/features/search.md`); POS also found nothing in
  150 schedules for every one of them. The 3 survivors (a split noise update in
  `core-noisy-lost-update`, two yields after local reads in `mcp-reused-id-http`) are
  very likely equivalent, but their spaces were not exhausted. The score (94%) excludes
  equivalent mutants; the raw score (46%) is the conservative number.
- **The operators are heuristic and syntactic.** They match names (`lock`,
  `transaction`, get/set-like calls, shared names from enclosing scopes) rather than
  types. Many sites are inside critical sections, which is why `SplitRMW` and
  `ReorderCommitPersist` produce mostly equivalent mutants.
- **Some operators only apply to core programs.** Of 100 mutants, 77 are in core twins.
  The framework twins are short and synchronize inside the framework or by
  construction (one tool call per turn), so `SplitRMW`, `ReorderCommitPersist`,
  `DropGuard` and `DropShield` rarely or never apply; the order-dependent tool twins get
  no mutant at all (making a scripted model issue the calls in one turn would need a
  framework-specific operator). Per-framework numbers rest on 1 to 7 mutants each.
- **Some kills are not concurrency faults.** `DropGuard` on a dedup check and some
  `AliasState` mutants are wrong in every order (killed by FIFO, and the outcome oracle
  cannot see them because the serial runs are wrong too). They still measure whether
  some oracle notices, but not search power.
- **Fixed: a program's KeyError was reported as `schedule-diverged`.** `run_schedule`
  caught every `LookupError` as a replay divergence. Divergence now raises its own
  `tf.ScheduleDiverged`, so a `KeyError` or `IndexError` from the program is a `crash`
  (regression test in `tests/test_core.py`). With the fix, dpor kills all 46 mutants
  (it was 45: one dpor run had mistaken a program error for its own divergence).
- **First-order mutants only**, one edit each, on 31 small twins. Higher-order mutants
  (e.g. `SplitRMW` after `RemoveLock`) are not generated.
