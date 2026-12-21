2 explorations x 20 schedules per entry. Oracle only: no history checkers, no invariants.

| entry | units | serial orders run | distinct serial outcomes | resumed runs | oracle found | checkers found | twin FP | seconds |
|---|---|---|---|---|---|---|---|---|
| core-lost-update | 2 | 2/2 | 1 | 0 | 2/2 | 2/2 | 0/40 | 0.0 |
| core-read-skew | 2 | 2/2 | 1 | 0 | 2/2 | 2/2 | 0/40 | 0.0 |
| core-write-skew | 2 | 2/2 | 2 | 0 | 2/2 | 2/2 | 0/40 | 0.0 |
| core-refund-before-cancel | 2 | 2/2 | 2 | 0 | 0/2 | 2/2 | 0/40 | 0.0 |
| core-retry-double-charge | 0 | 1/1 | 1 | 0 | 0/2 | 2/2 | 0/40 | 0.0 |
| core-handoff-race | 2 | 2/2 | 2 | 0 | 2/2 | 2/2 | 0/40 | 0.0 |
| core-resume-duplication | 2 | 2/2 | 2 | 0 | 0/2 | 2/2 | 0/40 | 0.0 |
| core-long-plan-overdraw | 2 | 2/2 | 2 | 0 | 1/2 | 1/2 | 0/40 | 0.1 |
| core-stale-message-list | 2 | 2/2 | 2 | 0 | 2/2 | 2/2 | 0/40 | 0.0 |
| core-noisy-lost-update | 6 | 24/720 | 1 | 0 | 2/2 | 2/2 | 0/40 | 0.1 |
| core-approval-revoked | 2 | 2/2 | 2 | 0 | 2/2 | 2/2 | 0/40 | 0.0 |
| core-cancel-lost-effect | 3 | 6/6 | 2 | 0 | 2/2 | 2/2 | 0/40 | 0.0 |
| core-early-signal-fan-in | 3 | 6/6 | 1 | 4 | 2/2 | 2/2 | 0/40 | 0.0 |
| core-duplicate-memory | 2 | 2/2 | 1 | 0 | 2/2 | 2/2 | 0/40 | 0.0 |
| core-approval-race | 4 | 24/24 | 3 | 22 | 0/2 | 2/2 | 0/40 | 0.0 |
| core-budget-fan-out | 3 | 6/6 | 1 | 0 | 2/2 | 2/2 | 0/40 | 0.0 |
| core-tenant-transport-leak | 2 | 2/2 | 2 | 0 | 0/2 | 2/2 | 0/40 | 0.0 |
| core-session-cache-regression | 2 | 2/2 | 1 | 0 | 0/2 | 2/2 | 0/40 | 0.0 |
| core-cancel-race | 2 | 2/2 | 1 | 0 | 0/2 | 2/2 | 0/40 | 0.0 |
| lg-toolnode-order | 12 | 24/479001600 | 1 | 0 | 0/2 | 2/2 | 0/40 | 29.3 |
| lg-toolnode-order-sync | 6 | 24/720 | 1 | 23 | 0/2 | 2/2 | no twin | 16.7 |
| lg-toolnode-order-latency | 12 | 24/479001600 | 1 | 0 | 0/2 | 2/2 | no twin | 12.8 |
| lg-max-concurrency | 12 | 24/479001600 | 1 | 0 | 0/2 | 2/2 | no twin | 7.4 |
| lg-command-messages | 12 | 24/479001600 | 1 | 0 | 0/2 | 2/2 | no twin | 9.3 |
| lg-parent-commands | 4 | 24/24 | 1 | 0 | 0/2 | 2/2 | no twin | 11.3 |
| lg-store-counter | 12 | 24/479001600 | 1 | 0 | 2/2 | 2/2 | 0/40 | 13.7 |
| lg-hitl-resume | 9 | 24/362880 | 1 | 23 | 2/2 | 2/2 | no twin | 11.9 |
| lg-sync-durability-order | 9 | 24/362880 | 1 | 24 | 0/2 | 2/2 | no twin | 9.3 |
| oa-tool-order | 19 | 24/121645100408832000 | 1 | 0 | 0/2 | 2/2 | 0/40 | 1.0 |
| oa-context-lost-update | 17 | 24/355687428096000 | 1 | 0 | 2/2 | 2/2 | 0/40 | 0.9 |
| oa-timeout-lost-effect | 5 | 24/120 | 1 | 0 | 0/2 | 2/2 | no twin | 0.4 |
| oa-shared-session | 3 | 6/6 | 1 | 0 | 0/2 | 2/2 | no twin | 0.4 |
| maf-tool-order | 3 | 6/6 | 1 | 0 | 0/2 | 2/2 | 0/40 | 0.4 |
| maf-superstep-counter | 4 | 24/24 | 1 | 0 | 2/2 | 2/2 | 0/40 | 4.4 |
| maf-stale-fan-in | 12 | 24/479001600 | 1 | 0 | 0/2 | 2/2 | 0/40 | 6.9 |
| adk-deleted-key | 6 | 24/720 | 1 | 24 | 2/2 | 2/2 | no twin | 7.0 |
| adk-scalar-merge | 6 | 24/720 | 1 | 24 | 0/2 | 2/2 | no twin | 7.5 |
| adk-abort-finished-call | 2 | 2/2 | 2 | 0 | 2/2 | 2/2 | no twin | 1.0 |
| adk-tool-order | 6 | 24/720 | 1 | 24 | 0/2 | 2/2 | no twin | 8.3 |
| adk-tool-counter | 6 | 24/720 | 1 | 24 | 2/2 | 2/2 | 0/40 | 13.5 |
| adk-parallel-agents | 2 | 2/2 | 1 | 0 | 2/2 | 2/2 | no twin | 1.5 |
| adk-workflow-join-loop | 8 | 24/40320 | 1 | 24 | 0/2 | 2/2 | 0/40 | 40.4 |
| mcp-progress-after-result | 2 | 2/2 | 1 | 2 | 0/2 | 2/2 | 0/40 | 3.0 |
| mcp-cancel-other-id | 3 | 6/6 | 1 | 6 | 0/2 | 2/2 | 0/40 | 0.5 |
| mcp-reused-id-http | 3 | 6/6 | 1 | 6 | 0/2 | 2/2 | 0/40 | 3.3 |
| mcp-tool-counter | 4 | 24/24 | 2 | 24 | 0/2 | 2/2 | 0/40 | 13.6 |
| mcp-tool-counter-client | 4 | 24/24 | 1 | 0 | 2/2 | 2/2 | 0/40 | 9.9 |
| mcp-progress-legacy-client | 3 | 6/6 | 1 | 6 | 0/2 | 2/2 | 0/40 | 7.9 |
| mem0-duplicate-add | 2 | 2/2 | 1 | 0 | 2/2 | 2/2 | 0/40 | 2.3 |
| mem0-duplicate-add-threads | 3 | 6/6 | 1 | 0 | 2/2 | 2/2 | no twin | 2.8 |
| mem0-partial-updates | 5 | 24/120 | 1 | 0 | 2/2 | 2/2 | 0/40 | 32.2 |
| mem0-partial-updates-threads | 3 | 6/6 | 1 | 0 | 2/2 | 2/2 | no twin | 6.3 |
| mem0-profile-lost-update | 5 | 24/120 | 2 | 0 | 2/2 | 2/2 | 0/40 | 44.7 |
| mem0-faiss-insert-swap | 3 | 6/6 | 2 | 0 | 2/2 | 2/2 | 0/40 | 9.4 |
| mem0-entity-upsert | 2 | 2/2 | 2 | 0 | 2/2 | 2/2 | 0/40 | 7.3 |
| mem0-entity-remove | 20 | 24/2432902008176640000 | 1 | 0 | 2/2 | 2/2 | 0/40 | 60.8 |
| langmem-profile-lost-update | 2 | 2/2 | 1 | 0 | 2/2 | 2/2 | 0/40 | 7.5 |
| langmem-cold-start-duplicates | 2 | 2/2 | 2 | 0 | 2/2 | 2/2 | 0/40 | 7.6 |
| langmem-delete-resurrected | 2 | 2/2 | 2 | 0 | 2/2 | 2/2 | 0/40 | 4.3 |

Oracle found 32/59 bugs; twin false positives 0/1720 schedules.

Skipped (no declared outcome or not importable): crew-parallel-listeners, crew-async-same-agent, crew-failed-async-sibling
