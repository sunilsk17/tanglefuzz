Median of 20 runs each; controlled = one POS schedule with all checks.

| entry | stock (ms) | controlled (ms) | ratio | steps |
|---|---|---|---|---|
| core-lost-update | 0.08 | 0.22 | 2.8x | 6 |
| core-read-skew | 0.08 | 0.22 | 2.9x | 7 |
| core-write-skew | 0.08 | 0.22 | 2.9x | 8 |
| core-refund-before-cancel | 0.08 | 0.15 | 1.9x | 2 |
| core-handoff-race | 0.08 | 0.20 | 2.6x | 5 |
| core-resume-duplication | 0.08 | 0.15 | 1.9x | 1 |
| core-long-plan-overdraw | 0.11 | 0.77 | 7.1x | 51 |
| core-stale-message-list | 0.08 | 0.20 | 2.5x | 5 |
| core-noisy-lost-update | 0.12 | 0.67 | 5.5x | 38 |
| core-approval-revoked | 0.09 | 0.21 | 2.4x | 5 |
| core-cancel-lost-effect | 0.08 | 0.15 | 1.9x | 1 |
| core-early-signal-fan-in | 0.09 | 0.29 | 3.3x | 10 |
| core-duplicate-memory | 0.08 | 0.21 | 2.8x | 8 |
| lg-toolnode-order | 10.82 | 8.63 | 0.8x | 9 |
| lg-toolnode-order-sync | 9.60 | 13.14 | 1.4x | 19 |
| lg-max-concurrency | 5.88 | 5.73 | 1.0x | 12 |
| lg-command-messages | 6.78 | 6.53 | 1.0x | 6 |
| lg-parent-commands | 8.75 | 8.62 | 1.0x | 5 |
| lg-store-counter | 6.99 | 6.71 | 1.0x | 12 |
| lg-hitl-resume | 4.56 | 9.36 | 2.1x | 63 |
| oa-tool-order | 4.42 | 4.46 | 1.0x | 5 |
| oa-context-lost-update | 3.26 | 3.54 | 1.1x | 6 |
| oa-shared-session | 5.68 | 3.19 | 0.6x | 15 |
| maf-tool-order | 1.94 | 2.11 | 1.1x | 5 |
| maf-superstep-counter | 1.08 | 1.46 | 1.3x | 5 |
| maf-stale-fan-in | 1.96 | 2.39 | 1.2x | 7 |

Median ratio 1.9x (range 0.6x to 7.1x) over 26 entries.
