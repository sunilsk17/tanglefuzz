Median of 20 runs each; controlled = one POS schedule with all checks.

| entry | stock (ms) | controlled (ms) | ratio | steps |
|---|---|---|---|---|
| core-lost-update | 0.08 | 0.23 | 2.8x | 6 |
| core-read-skew | 0.09 | 0.25 | 2.8x | 7 |
| core-write-skew | 0.08 | 0.28 | 3.3x | 8 |
| core-refund-before-cancel | 0.09 | 0.18 | 2.0x | 2 |
| core-handoff-race | 0.09 | 0.23 | 2.6x | 5 |
| core-resume-duplication | 0.09 | 0.18 | 2.0x | 1 |
| core-long-plan-overdraw | 0.12 | 0.88 | 7.3x | 51 |
| core-stale-message-list | 0.08 | 0.22 | 2.6x | 5 |
| core-noisy-lost-update | 0.16 | 0.83 | 5.1x | 38 |
| core-approval-revoked | 0.10 | 0.24 | 2.5x | 5 |
| core-cancel-lost-effect | 0.09 | 0.17 | 1.8x | 1 |
| core-early-signal-fan-in | 0.10 | 0.33 | 3.3x | 10 |
| core-duplicate-memory | 0.09 | 0.25 | 2.8x | 8 |
| core-budget-fan-out | 0.08 | 0.30 | 3.7x | 9 |
| core-tenant-transport-leak | 0.08 | 0.22 | 2.9x | 8 |
| core-session-cache-regression | 0.08 | 0.21 | 2.5x | 7 |
| core-cancel-race | 0.08 | 0.17 | 2.2x | 4 |
| lg-toolnode-order | 11.82 | 11.27 | 1.0x | 9 |
| lg-toolnode-order-sync | 12.75 | 15.42 | 1.2x | 19 |
| lg-max-concurrency | 7.24 | 6.58 | 0.9x | 12 |
| lg-command-messages | 8.39 | 7.57 | 0.9x | 6 |
| lg-parent-commands | 10.23 | 9.69 | 0.9x | 5 |
| lg-store-counter | 6.47 | 6.01 | 0.9x | 12 |
| lg-hitl-resume | 4.76 | 11.16 | 2.3x | 63 |
| lg-sync-durability-order | 4.02 | 7.63 | 1.9x | 28 |
| oa-tool-order | 4.88 | 5.46 | 1.1x | 5 |
| oa-context-lost-update | 4.17 | 4.43 | 1.1x | 6 |
| oa-shared-session | 7.20 | 4.08 | 0.6x | 15 |
| maf-tool-order | 2.38 | 2.68 | 1.1x | 5 |
| maf-superstep-counter | 1.37 | 1.83 | 1.3x | 5 |
| maf-stale-fan-in | 2.25 | 2.83 | 1.3x | 7 |
| adk-deleted-key | 6.57 | 7.01 | 1.1x | 6 |
| adk-scalar-merge | 5.99 | 6.56 | 1.1x | 6 |
| adk-abort-finished-call | 2.17 | 5.33 | 2.5x | 3 |
| adk-tool-order | 6.81 | 7.09 | 1.0x | 5 |
| adk-tool-counter | 5.98 | 6.51 | 1.1x | 6 |
| adk-parallel-agents | 7.02 | 8.03 | 1.1x | 8 |
| adk-workflow-join-loop | 16.34 | 17.32 | 1.1x | 4 |
| mcp-tool-counter | 4.87 | 5.90 | 1.2x | 26 |
| mcp-tool-counter-client | 3.39 | 4.34 | 1.3x | 18 |
| mem0-duplicate-add | 26.72 | 7.68 | 0.3x | 18 |
| mem0-duplicate-add-threads | 19.89 | 8.71 | 0.4x | 11 |
| mem0-partial-updates | 18.65 | 13.87 | 0.7x | 14 |
| mem0-partial-updates-threads | 20.87 | 20.36 | 1.0x | 13 |
| mem0-profile-lost-update | 53.40 | 21.71 | 0.4x | 27 |
| mem0-faiss-insert-swap | 23.36 | 12.47 | 0.5x | 14 |
| mem0-entity-upsert | 25.37 | 19.09 | 0.8x | 30 |
| mem0-entity-remove | 37.34 | 32.49 | 0.9x | 44 |
| langmem-profile-lost-update | 23.39 | 23.58 | 1.0x | 22 |
| langmem-cold-start-duplicates | 25.00 | 19.95 | 0.8x | 19 |
| langmem-delete-resurrected | 12.43 | 12.87 | 1.0x | 14 |

Median ratio 1.1x (range 0.3x to 7.3x) over 51 entries.
