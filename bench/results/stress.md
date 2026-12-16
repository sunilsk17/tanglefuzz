Stress mode: up to 1 ms of random delay at every gate, 200 runs per entry (20 for entries that sleep on real time). Controlled columns: per-schedule hit rate from bench/results/all.md.

| entry | stress hit rate | first hit | wall time (s) | FIFO | random | POS |
|---|---|---|---|---|---|---|
| core-lost-update | 200/200 (100%) | 1 | 0.7 | 100% | 77% | 52% |
| core-read-skew | 2/200 (1%) | 140 | 0.9 | 0% | 24% | 31% |
| core-write-skew | 200/200 (100%) | 1 | 0.9 | 100% | 90% | 62% |
| core-refund-before-cancel | 87/200 (44%) | 1 | 0.2 | 0% | 51% | 52% |
| core-retry-double-charge | 20/20 (100%) | 1 | 120.2 | 100% | 100% | 100% |
| core-handoff-race | 200/200 (100%) | 1 | 0.7 | 100% | 77% | 52% |
| core-resume-duplication | 87/200 (44%) | 1 | 0.3 | 0% | 51% | 52% |
| core-long-plan-overdraw | 0/200 (0%) | - | 10.2 | 0% | 0% | 7% |
| core-stale-message-list | 200/200 (100%) | 1 | 0.7 | 100% | 64% | 42% |
| core-noisy-lost-update | 200/200 (100%) | 1 | 1.9 | 100% | 77% | 49% |
| core-approval-revoked | 199/200 (100%) | 1 | 0.7 | 100% | 52% | 34% |
| core-cancel-lost-effect | 112/200 (56%) | 2 | 0.3 | 100% | 25% | 16% |
| core-early-signal-fan-in | 1/200 (0%) | 7 | 1.2 | 0% | 35% | 53% |
| core-duplicate-memory | 200/200 (100%) | 1 | 0.9 | 100% | 90% | 62% |
| lg-toolnode-order | 199/200 (100%) | 1 | 2.8 | 0% | 100% | 99% |
| lg-toolnode-order-sync | 184/200 (92%) | 1 | 2.6 | 0% | 77% | 82% |
| lg-toolnode-order-latency | 20/20 (100%) | 1 | 100.4 | 100% | 100% | 100% |
| lg-max-concurrency | 200/200 (100%) | 1 | 2.4 | 100% | 95% | 76% |
| lg-command-messages | 200/200 (100%) | 1 | 2.4 | 100% | 100% | 100% |
| lg-parent-commands | 200/200 (100%) | 1 | 2.5 | 100% | 100% | 100% |
| lg-store-counter | 200/200 (100%) | 1 | 2.8 | 100% | 62% | 34% |
| lg-hitl-resume | 200/200 (100%) | 1 | 6.0 | 100% | 83% | 77% |
| lg-sync-durability-order | 163/200 (82%) | 1 | 1.2 | 0% | 57% | 60% |
| oa-tool-order | 161/200 (80%) | 1 | 1.7 | 0% | 84% | 82% |
| oa-context-lost-update | 194/200 (97%) | 1 | 1.8 | 100% | 52% | 34% |
| oa-timeout-lost-effect | 20/20 (100%) | 1 | 100.2 | 100% | 100% | 100% |
| oa-shared-session | 200/200 (100%) | 1 | 1.9 | 100% | 65% | 38% |
| maf-tool-order | 165/200 (82%) | 1 | 1.2 | 0% | 84% | 82% |
| maf-superstep-counter | 200/200 (100%) | 1 | 1.0 | 100% | 100% | 100% |
| maf-stale-fan-in | 200/200 (100%) | 1 | 1.6 | 100% | 100% | 100% |
| adk-deleted-key | 111/200 (56%) | 7 | 2.3 | 100% | 52% | 49% |
| adk-scalar-merge | 78/200 (39%) | 1 | 2.2 | 0% | 49% | 49% |
| adk-abort-finished-call | 0/200 (0%) | - | 0.8 | 0% | 25% | 34% |
| adk-tool-order | 157/200 (78%) | 1 | 2.0 | 0% | 84% | 82% |
| adk-tool-counter | 193/200 (96%) | 1 | 2.1 | 100% | 75% | 67% |
| adk-parallel-agents | 149/200 (74%) | 1 | 2.1 | 100% | 40% | 21% |
| adk-workflow-join-loop | 0/200 (0%) | - | 4.2 | 0% | 25% | 34% |
| crew-parallel-listeners | 89/200 (44%) | 1 | 1.7 | 100% | 48% | 42% |
| crew-async-same-agent | 200/200 (100%) | 1 | 7.1 | 100% | 100% | 96% |
| crew-failed-async-sibling | 200/200 (100%) | 1 | 208.9 | 100% | 100% | 66% |

Stress found 37 of 40 entries at least once; median hit rate 100%.
