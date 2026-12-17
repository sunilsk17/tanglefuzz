Predict-then-confirm from one FIFO run (seed 0). POS: 10 explorations x 50 schedules. `first` = replays to the first confirmed-harmful run with one of the entry's kinds (the observed run not counted).

| entry | fifo | candidates | harmful / benign / infeasible | first | pos first | twin candidates | twin harmful |
|---|---|---|---|---|---|---|---|
| core-lost-update | yes | 8 | 6 / 2 / 0 | 1 | 1.5 | 0 | 0 |
| core-read-skew | no | 6 | 3 / 3 / 0 | 1 | 2.3 | 0 | 0 |
| core-write-skew | yes | 9 | 7 / 2 / 0 | 3 | 1.4 | 0 | 0 |
| core-refund-before-cancel | no | 1 | 1 / 0 / 0 | 1 | 1.6 | 0 | 0 |
| core-retry-double-charge | yes | 0 | 0 / 0 / 0 | - | 1.0 | 0 | 0 |
| core-handoff-race | yes | 8 | 6 / 2 / 0 | 1 | 1.5 | 1 | 0 |
| core-resume-duplication | no | 1 | 1 / 0 / 0 | 1 | 1.6 | 1 | 0 |
| core-long-plan-overdraw | no | 8 | 7 / 1 / 0 | - (other kinds) | 16.6 | 0 | 0 |
| core-stale-message-list | yes | 5 | 3 / 2 / 0 | 1 | 1.5 | 0 | 0 |
| core-noisy-lost-update | yes | 38 | 36 / 2 / 0 | 1 | 2.3 | 30 | 0 |
| core-approval-revoked | yes | 4 | 2 / 2 / 0 | 2 | 3.4 | 4 | 0 |
| core-cancel-lost-effect | yes | 3 | 0 / 3 / 0 | - | 4.6 | 2 | 0 |
| core-early-signal-fan-in | no | 16 | 7 / 8 / 1 | 1 | 1.5 | 2 | 0 |
| core-duplicate-memory | yes | 10 | 10 / 0 / 0 | 1 | 1.4 | 0 | 0 |
| core-approval-race | yes | 5 | 3 / 2 / 0 | 1 | 1.7 | 6 | 0 |
| core-budget-fan-out | yes | 24 | 24 / 0 / 0 | 1 | 1.3 | 0 | 0 |
| core-tenant-transport-leak | yes | 11 | 8 / 3 / 0 | 1 | 2.5 | 8 | 0 |
| core-session-cache-regression | no | 6 | 1 / 5 / 0 | 1 | 5.8 | 6 | 0 |
| core-cancel-race | no | 4 | 2 / 2 / 0 | 1 | 3.2 | 2 | 0 |
| lg-toolnode-order | no | 18 | 10 / 0 / 8 | 1 | 1.0 | 0 | 0 |
| lg-toolnode-order-sync | no | 60 | 19 / 25 / 16 | 1 | 1.6 | - | no twin |
| lg-toolnode-order-latency | yes | 18 | 10 / 0 / 8 | 1 | 1.0 | - | no twin |
| lg-max-concurrency | yes | 36 | 24 / 0 / 12 | 1 | 1.4 | - | no twin |
| lg-command-messages | yes | 3 | 1 / 0 / 2 | 1 | 1.0 | - | no twin |
| lg-parent-commands | yes | 3 | 3 / 0 / 0 | 1 | 1.0 | - | no twin |
| lg-store-counter | yes | 21 | 7 / 6 / 8 | 1 | 4.0 | 19 | 0 |
| lg-hitl-resume | yes | 108 | 33 / 0 / 75 | 1 | 1.1 | - | no twin |
| lg-sync-durability-order | no | 95 | 23 / 22 / 50 | 2 | 2.4 | - | no twin |
| oa-tool-order | no | 3 | 3 / 0 / 0 | 1 | 1.4 | 0 | 0 |
| oa-context-lost-update | yes | 4 | 2 / 2 / 0 | 1 | 3.4 | 2 | 0 |
| oa-timeout-lost-effect | yes | 3 | 2 / 0 / 1 | 1 | 1.0 | - | no twin |
| oa-shared-session | yes | 46 | 27 / 13 / 6 | 1 | 3.2 | - | no twin |
| maf-tool-order | no | 3 | 3 / 0 / 0 | 1 | 1.4 | 0 | 0 |
| maf-superstep-counter | yes | 4 | 4 / 0 / 0 | 1 | 1.0 | 6 | 0 |
| maf-stale-fan-in | yes | 7 | 2 / 0 / 5 | 1 | 1.0 | 7 | 0 |
| adk-deleted-key | yes | 4 | 3 / 1 / 0 | 2 | 1.6 | - | no twin |
| adk-scalar-merge | no | 2 | 1 / 1 / 0 | 1 | 3.3 | - | no twin |
| adk-abort-finished-call | no | 2 | 2 / 0 / 0 | 2 | 2.9 | - | no twin |
| adk-tool-order | no | 3 | 3 / 0 / 0 | 1 | 1.4 | - | no twin |
| adk-tool-counter | yes | 4 | 3 / 1 / 0 | 1 | 2.2 | 4 | 0 |
| adk-parallel-agents | yes | 14 | 5 / 9 / 0 | 1 | 4.1 | - | no twin |
| adk-workflow-join-loop | no | 4 | 1 / 2 / 1 | 3 | 2.9 | 4 | 0 |
| mcp-progress-after-result | no | 30 | 8 / 22 / 0 | 14 | 2.0 | 14 | 0 |
| mcp-cancel-other-id | yes | 14 | 6 / 0 / 8 | 1 | 1.0 | 16 | 0 |
| mcp-reused-id-http | yes | 32 | 27 / 1 / 4 | 1 | 1.5 | 33 | 0 |
| mcp-tool-counter | yes | 95 | 49 / 37 / 9 | 2 | 3.9 | 82 | 0 |
| mcp-tool-counter-client | yes | 76 | 34 / 42 / 0 | 1 | 6.0 | 37 | 0 |
| mcp-progress-legacy-client | no | 39 | 8 / 23 / 8 | 17 | 1.9 | 21 | 0 |
| mem0-duplicate-add | yes | 99 | 63 / 36 / 0 | 1 | 3.8 | 0 | 0 |
| mem0-duplicate-add-threads | yes | 19 | 11 / 8 / 0 | 1 | 2.6 | - | no twin |
| mem0-partial-updates | yes | 19 | 11 / 8 / 0 | 2 | 3.3 | 0 | 0 |
| mem0-partial-updates-threads | yes | 16 | 8 / 6 / 2 | 1 | 3.1 | - | no twin |
| mem0-profile-lost-update | yes | 96 | 64 / 32 / 0 | 1 | 2.0 | 0 | 0 |
| mem0-faiss-insert-swap | no | 9 | 1 / 8 / 0 | 1 | 5.0 | 7 | 0 |
| mem0-entity-upsert | yes | 193 | 134 / 59 / 0 | 1 | 2.5 | 17 | 0 |
| mem0-entity-remove | yes | 42 | 24 / 18 / 0 | 1 | 3.8 | 7 | 0 |
| langmem-profile-lost-update | yes | 99 | 93 / 6 / 0 | 1 | 1.7 | 20 | 0 |
| langmem-cold-start-duplicates | yes | 80 | 74 / 6 / 0 | 1 | 2.3 | 19 | 0 |
| langmem-delete-resurrected | yes | 20 | 14 / 6 / 0 | 4 | 3.1 | 10 | 0 |

| measure | value |
|---|---|
| entries | 59 |
| bug confirmed from the FIFO run alone | 56/59 |
| ... of the entries FIFO itself misses | 18/19 |
| mean replays to first find | 1.8 |
| median replays to first find | 1.0 |
| mean replays to first find, FIFO misses | 2.8 |
| mean POS schedules to first find, same entries | 2.3 |
| candidates (total) | 1610 |
| replays: harmful / benign / infeasible | 947 / 439 / 224 |
| twins with a confirmed-harmful race | 0/43 |
| twin replays (all must be benign or infeasible) | 387 |

Skipped: crew-parallel-listeners (cannot import: crewai); crew-async-same-agent (cannot import: crewai); crew-failed-async-sibling (cannot import: crewai)
