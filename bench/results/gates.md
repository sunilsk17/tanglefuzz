10 explorations x 50 schedules per cell. Each cell: found rate / mean schedules to first find / per-schedule hit rate.

| entry | pos@llm | pos@tools | pos@state | pos | twin FP |
|---|---|---|---|---|---|
| core-lost-update | 100% / 1.0 / 100% | 100% / 1.0 / 100% | 100% / 1.5 / 50% | 100% / 1.5 / 50% | no twin |
| core-read-skew | 0% / - / 0% | 0% / - / 0% | 100% / 2.3 / 30% | 100% / 2.3 / 30% | no twin |
| core-write-skew | 100% / 1.0 / 100% | 100% / 1.0 / 100% | 100% / 1.4 / 60% | 100% / 1.4 / 60% | no twin |
| core-refund-before-cancel | 0% / - / 0% | 100% / 1.6 / 54% | 100% / 1.6 / 54% | 100% / 1.6 / 54% | no twin |
| core-retry-double-charge | 100% / 1.0 / 100% | 100% / 1.0 / 100% | 100% / 1.0 / 100% | 100% / 1.0 / 100% | no twin |
| core-handoff-race | 100% / 1.0 / 100% | 100% / 1.0 / 100% | 100% / 1.5 / 50% | 100% / 1.5 / 50% | no twin |
| core-resume-duplication | 0% / - / 0% | 0% / - / 0% | 0% / - / 0% | 100% / 1.6 / 54% | no twin |
| core-long-plan-overdraw | 100% / 1.0 / 100% | 100% / 1.0 / 100% | 100% / 16.6 / 6% | 100% / 16.6 / 6% | no twin |
| core-stale-message-list | 100% / 1.0 / 100% | 100% / 1.0 / 100% | 100% / 1.5 / 40% | 100% / 1.5 / 40% | no twin |
| core-noisy-lost-update | 100% / 1.0 / 100% | 100% / 1.0 / 100% | 100% / 2.3 / 48% | 100% / 2.3 / 48% | no twin |
| core-approval-revoked | 100% / 1.6 / 54% | 100% / 1.6 / 54% | 100% / 3.4 / 33% | 100% / 3.4 / 33% | no twin |
| core-cancel-lost-effect | 0% / - / 0% | 0% / - / 0% | 0% / - / 0% | 100% / 4.6 / 15% | no twin |
| core-early-signal-fan-in | 100% / 1.0 / 100% | 100% / 1.0 / 100% | 100% / 1.5 / 52% | 100% / 1.5 / 52% | no twin |
| core-duplicate-memory | 100% / 1.0 / 100% | 100% / 1.0 / 100% | 100% / 1.4 / 60% | 100% / 1.4 / 60% | no twin |
| lg-toolnode-order | 0% / - / 0% | 100% / 1.0 / 99% | 100% / 1.0 / 99% | 100% / 1.0 / 99% | no twin |
| lg-toolnode-order-sync | 0% / - / 0% | 100% / 1.6 / 82% | 100% / 1.6 / 82% | 100% / 1.6 / 82% | no twin |
| lg-toolnode-order-latency | 100% / 1.0 / 100% | 100% / 1.0 / 100% | 100% / 1.0 / 100% | 100% / 1.0 / 100% | no twin |
| lg-max-concurrency | 0% / - / 0% | 0% / - / 0% | 0% / - / 0% | 100% / 1.4 / 77% | no twin |
| lg-command-messages | 100% / 1.0 / 100% | 100% / 1.0 / 100% | 100% / 1.0 / 100% | 100% / 1.0 / 100% | no twin |
| lg-parent-commands | 100% / 1.0 / 100% | 100% / 1.0 / 100% | 100% / 1.0 / 100% | 100% / 1.0 / 100% | no twin |
| lg-store-counter | 100% / 1.0 / 100% | 100% / 2.9 / 34% | 100% / 4.0 / 34% | 100% / 4.0 / 34% | no twin |
| lg-hitl-resume | 0% / - / 0% | 0% / - / 0% | 100% / 1.1 / 79% | 100% / 1.1 / 79% | no twin |
| lg-sync-durability-order | 0% / - / 0% | 0% / - / 0% | 0% / - / 0% | 100% / 2.4 / 60% | no twin |
| oa-tool-order | 0% / - / 0% | 100% / 1.4 / 83% | 100% / 1.4 / 83% | 100% / 1.4 / 83% | no twin |
| oa-context-lost-update | 0% / - / 0% | 0% / - / 0% | 0% / - / 0% | 100% / 3.4 / 33% | no twin |
| oa-timeout-lost-effect | 100% / 1.0 / 100% | 100% / 1.0 / 100% | 100% / 1.0 / 100% | 100% / 1.0 / 100% | no twin |
| oa-shared-session | 100% / 3.2 / 33% | 100% / 3.2 / 33% | 100% / 4.2 / 25% | 100% / 3.2 / 36% | no twin |
| maf-tool-order | 0% / - / 0% | 100% / 1.4 / 83% | 100% / 1.4 / 83% | 100% / 1.4 / 83% | no twin |
| maf-superstep-counter | 100% / 1.0 / 100% | 100% / 1.0 / 100% | 100% / 1.0 / 100% | 100% / 1.0 / 100% | no twin |
| maf-stale-fan-in | 100% / 1.0 / 100% | 100% / 1.0 / 100% | 100% / 1.0 / 100% | 100% / 1.0 / 100% | no twin |
| adk-deleted-key | 100% / 1.4 / 51% | 100% / 1.6 / 51% | 100% / 1.6 / 51% | 100% / 1.6 / 51% | no twin |
| adk-scalar-merge | 0% / - / 0% | 100% / 3.3 / 49% | 100% / 3.3 / 49% | 100% / 3.3 / 49% | no twin |
| adk-abort-finished-call | 100% / 1.6 / 54% | 100% / 2.9 / 36% | 100% / 2.9 / 36% | 100% / 2.9 / 36% | no twin |
| adk-tool-order | 0% / - / 0% | 100% / 1.4 / 83% | 100% / 1.4 / 83% | 100% / 1.4 / 83% | no twin |
| adk-tool-counter | 100% / 1.0 / 100% | 100% / 2.2 / 65% | 100% / 2.2 / 65% | 100% / 2.2 / 65% | no twin |
| adk-parallel-agents | 100% / 1.7 / 33% | 100% / 4.1 / 20% | 100% / 4.1 / 20% | 100% / 4.1 / 20% | no twin |
| adk-workflow-join-loop | 100% / 2.9 / 36% | 100% / 2.9 / 36% | 100% / 2.9 / 36% | 100% / 2.9 / 36% | no twin |
| crew-parallel-listeners | 0% / - / 0% | 0% / - / 0% | 100% / 2.2 / 41% | 100% / 2.2 / 41% | no twin |
| crew-async-same-agent | 100% / 1.1 / 97% | 100% / 1.1 / 97% | 100% / 1.1 / 97% | 100% / 1.1 / 97% | no twin |
| crew-failed-async-sibling | 100% / 1.3 / 64% | 100% / 1.3 / 64% | 100% / 1.3 / 64% | 100% / 1.3 / 64% | no twin |

| strategy | entries found (any exploration) | mean found rate | mean first | twin FP |
|---|---|---|---|---|
| pos@llm | 25/40 | 62% | 1.3 | 0/0 |
| pos@tools | 32/40 | 80% | 1.6 | 0/0 |
| pos@state | 35/40 | 88% | 2.3 | 0/0 |
| pos | 40/40 | 100% | 2.3 | 0/0 |
