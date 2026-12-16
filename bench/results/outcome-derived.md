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
| lg-toolnode-order | 12 | 24/479001600 | 1 | 0 | 0/2 | 2/2 | 0/40 | 28.9 |
| lg-toolnode-order-sync | 6 | 24/720 | 1 | 23 | 0/2 | 2/2 | no twin | 19.2 |
| lg-toolnode-order-latency | 12 | 24/479001600 | 1 | 0 | 0/2 | 2/2 | no twin | 12.6 |
| lg-max-concurrency | 12 | 24/479001600 | 1 | 0 | 0/2 | 2/2 | no twin | 7.7 |
| lg-command-messages | 12 | 24/479001600 | 1 | 0 | 0/2 | 2/2 | no twin | 9.4 |
| lg-parent-commands | 4 | 24/24 | 1 | 0 | 0/2 | 2/2 | no twin | 13.1 |
| lg-store-counter | 12 | 24/479001600 | 1 | 0 | 2/2 | 2/2 | 0/40 | 15.5 |
| lg-hitl-resume | 9 | 24/362880 | 1 | 23 | 2/2 | 2/2 | no twin | 12.8 |
| lg-sync-durability-order | 9 | 24/362880 | 1 | 24 | 0/2 | 2/2 | no twin | 10.2 |
| oa-tool-order | 19 | 24/121645100408832000 | 1 | 0 | 0/2 | 2/2 | 0/40 | 1.3 |
| oa-context-lost-update | 17 | 24/355687428096000 | 1 | 0 | 2/2 | 2/2 | 0/40 | 0.7 |
| oa-timeout-lost-effect | 5 | 24/120 | 1 | 0 | 0/2 | 2/2 | no twin | 0.3 |
| oa-shared-session | 3 | 6/6 | 1 | 0 | 0/2 | 2/2 | no twin | 0.3 |
| maf-tool-order | 3 | 6/6 | 1 | 0 | 0/2 | 2/2 | 0/40 | 0.3 |
| maf-superstep-counter | 4 | 24/24 | 1 | 0 | 2/2 | 2/2 | 0/40 | 4.5 |
| maf-stale-fan-in | 12 | 24/479001600 | 1 | 0 | 0/2 | 2/2 | 0/40 | 7.5 |
| adk-deleted-key | 6 | 24/720 | 1 | 24 | 2/2 | 2/2 | no twin | 8.5 |
| adk-scalar-merge | 6 | 24/720 | 1 | 24 | 0/2 | 2/2 | no twin | 6.3 |
| adk-abort-finished-call | 2 | 2/2 | 2 | 0 | 2/2 | 2/2 | no twin | 0.7 |
| adk-tool-order | 6 | 24/720 | 1 | 24 | 0/2 | 2/2 | no twin | 7.4 |
| adk-tool-counter | 6 | 24/720 | 1 | 24 | 2/2 | 2/2 | 0/40 | 14.6 |
| adk-parallel-agents | 2 | 2/2 | 1 | 0 | 2/2 | 2/2 | no twin | 1.3 |
| adk-workflow-join-loop | 8 | 24/40320 | 1 | 24 | 0/2 | 2/2 | 0/40 | 43.2 |

Oracle found 19/37 bugs; twin false positives 0/920 schedules.

Skipped (no declared outcome or not importable): crew-parallel-listeners, crew-async-same-agent, crew-failed-async-sibling
