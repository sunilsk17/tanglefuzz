Stress mode: up to 1 ms of random delay at every gate, 200 runs per entry (20 for entries that sleep on real time). Controlled columns: per-schedule hit rate from bench/results/all.json and bench/results/crewai.json.

| entry | stress hit rate | first hit | wall time (s) | FIFO | random | POS |
|---|---|---|---|---|---|---|
| core-lost-update | 200/200 (100%) | 1 | 0.7 | 100% | 77% | 52% |
| core-read-skew | 2/200 (1%) | 140 | 1.0 | 0% | 24% | 31% |
| core-write-skew | 200/200 (100%) | 1 | 1.0 | 100% | 90% | 62% |
| core-refund-before-cancel | 87/200 (44%) | 1 | 0.3 | 0% | 51% | 52% |
| core-retry-double-charge | 20/20 (100%) | 1 | 120.2 | 100% | 100% | 100% |
| core-handoff-race | 200/200 (100%) | 1 | 0.8 | 100% | 77% | 52% |
| core-resume-duplication | 86/200 (43%) | 1 | 0.3 | 0% | 51% | 52% |
| core-long-plan-overdraw | 0/200 (0%) | - | 10.7 | 0% | 0% | 7% |
| core-stale-message-list | 200/200 (100%) | 1 | 0.8 | 100% | 64% | 42% |
| core-noisy-lost-update | 200/200 (100%) | 1 | 2.0 | 100% | 77% | 49% |
| core-approval-revoked | 199/200 (100%) | 1 | 0.8 | 100% | 52% | 34% |
| core-cancel-lost-effect | 112/200 (56%) | 2 | 0.3 | 100% | 25% | 16% |
| core-early-signal-fan-in | 1/200 (0%) | 7 | 1.2 | 0% | 35% | 53% |
| core-duplicate-memory | 200/200 (100%) | 1 | 1.0 | 100% | 90% | 62% |
| core-approval-race | 20/20 (100%) | 1 | 20.1 | 100% | 51% | 34% |
| core-budget-fan-out | 200/200 (100%) | 1 | 0.8 | 100% | 97% | 85% |
| core-tenant-transport-leak | 200/200 (100%) | 1 | 1.0 | 100% | 66% | 47% |
| core-session-cache-regression | 87/200 (44%) | 1 | 1.2 | 0% | 24% | 17% |
| core-cancel-race | 95/200 (48%) | 2 | 0.5 | 0% | 27% | 17% |
| lg-toolnode-order | 199/200 (100%) | 1 | 3.1 | 0% | 100% | 99% |
| lg-toolnode-order-sync | 179/200 (90%) | 1 | 2.9 | 0% | 77% | 82% |
| lg-toolnode-order-latency | 20/20 (100%) | 1 | 100.4 | 100% | 100% | 100% |
| lg-max-concurrency | 200/200 (100%) | 1 | 2.5 | 100% | 95% | 76% |
| lg-command-messages | 200/200 (100%) | 1 | 2.5 | 100% | 100% | 100% |
| lg-parent-commands | 200/200 (100%) | 1 | 2.7 | 100% | 100% | 100% |
| lg-store-counter | 199/200 (100%) | 1 | 2.8 | 100% | 62% | 34% |
| lg-hitl-resume | 197/200 (98%) | 1 | 6.4 | 100% | 83% | 77% |
| lg-sync-durability-order | 157/200 (78%) | 1 | 1.4 | 0% | 57% | 60% |
| oa-tool-order | 161/200 (80%) | 1 | 1.8 | 0% | 84% | 82% |
| oa-context-lost-update | 194/200 (97%) | 1 | 2.0 | 100% | 52% | 34% |
| oa-timeout-lost-effect | 20/20 (100%) | 1 | 100.2 | 100% | 100% | 100% |
| oa-shared-session | 200/200 (100%) | 1 | 2.2 | 100% | 65% | 38% |
| maf-tool-order | 164/200 (82%) | 1 | 1.4 | 0% | 84% | 82% |
| maf-superstep-counter | 200/200 (100%) | 1 | 1.1 | 100% | 100% | 100% |
| maf-stale-fan-in | 200/200 (100%) | 1 | 1.7 | 100% | 100% | 100% |
| adk-deleted-key | 106/200 (53%) | 7 | 2.5 | 100% | 52% | 49% |
| adk-scalar-merge | 79/200 (40%) | 1 | 2.7 | 0% | 49% | 49% |
| adk-abort-finished-call | 0/200 (0%) | - | 0.7 | 0% | 25% | 34% |
| adk-tool-order | 151/200 (76%) | 1 | 2.3 | 0% | 84% | 82% |
| adk-tool-counter | 196/200 (98%) | 1 | 2.2 | 100% | 75% | 67% |
| adk-parallel-agents | 147/200 (74%) | 1 | 2.7 | 100% | 40% | 21% |
| adk-workflow-join-loop | 0/200 (0%) | - | 3.6 | 0% | 25% | 34% |
| mcp-progress-after-result | 0/20 (0%) | - | 20.6 | 0% | 39% | 59% |
| mcp-cancel-other-id | 20/20 (100%) | 1 | 622.9 | 100% | 100% | 100% |
| mcp-reused-id-http | 20/20 (100%) | 1 | 600.8 | 100% | 98% | 76% |
| mcp-tool-counter | 184/200 (92%) | 1 | 5.2 | 100% | 47% | 24% |
| mcp-tool-counter-client | 200/200 (100%) | 1 | 3.3 | 100% | 48% | 19% |
| mcp-progress-legacy-client | 0/20 (0%) | - | 20.6 | 0% | 40% | 57% |
| crew-parallel-listeners | 120/200 (60%) | 1 | 2.3 | 100% | 48% | 42% |
| crew-async-same-agent | 200/200 (100%) | 1 | 5.8 | 100% | 100% | 96% |
| crew-failed-async-sibling | 198/200 (99%) | 1 | 207.8 | 100% | 100% | 66% |
| mem0-duplicate-add | 200/200 (100%) | 1 | 3.5 | 100% | 73% | 33% |
| mem0-duplicate-add-threads | 200/200 (100%) | 1 | 2.2 | 100% | 64% | 33% |
| mem0-partial-updates | 87/200 (44%) | 2 | 3.9 | 100% | 56% | 34% |
| mem0-partial-updates-threads | 200/200 (100%) | 1 | 3.5 | 100% | 64% | 44% |
| mem0-profile-lost-update | 192/200 (96%) | 1 | 6.0 | 100% | 85% | 39% |
| mem0-faiss-insert-swap | 39/200 (20%) | 3 | 3.4 | 0% | 18% | 17% |
| mem0-entity-upsert | 200/200 (100%) | 1 | 7.0 | 100% | 72% | 45% |
| mem0-entity-remove | 198/200 (99%) | 1 | 10.7 | 100% | 57% | 36% |
| langmem-profile-lost-update | 200/200 (100%) | 1 | 7.5 | 100% | 99% | 67% |
| langmem-cold-start-duplicates | 200/200 (100%) | 1 | 5.7 | 100% | 98% | 64% |
| langmem-delete-resurrected | 93/200 (46%) | 5 | 4.4 | 100% | 52% | 32% |

Stress found 57 of 62 entries at least once; median hit rate 99%.
