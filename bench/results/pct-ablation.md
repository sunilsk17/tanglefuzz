20 explorations x 50 schedules per cell. Each cell: found rate / mean schedules to first find / per-schedule hit rate.

| entry | pct-d2 | pct-d2-k100 | pct-d3 | pct-d3-k100 | twin FP |
|---|---|---|---|---|---|
| core-lost-update | 100% / 2.5 / 34% | 55% / 12.2 / 2% | 100% / 1.9 / 57% | 75% / 11.1 / 4% | no twin |
| core-read-skew | 100% / 4.0 / 22% | 50% / 13.9 / 2% | 100% / 2.4 / 30% | 80% / 20.4 / 3% | no twin |
| core-write-skew | 100% / 1.8 / 37% | 65% / 10.6 / 3% | 100% / 1.4 / 63% | 95% / 12.7 / 6% | no twin |
| core-refund-before-cancel | 100% / 2.2 / 46% | 100% / 2.6 / 45% | 100% / 2.0 / 54% | 100% / 2.1 / 49% | no twin |
| core-retry-double-charge | 100% / 1.0 / 100% | 100% / 1.0 / 100% | 100% / 1.0 / 100% | 100% / 1.0 / 100% | no twin |
| core-handoff-race | 100% / 2.3 / 34% | 55% / 12.2 / 2% | 100% / 1.6 / 58% | 75% / 11.1 / 4% | no twin |
| core-resume-duplication | 100% / 2.2 / 46% | 100% / 2.6 / 45% | 100% / 2.0 / 54% | 100% / 2.1 / 49% | no twin |
| core-long-plan-overdraw | 100% / 12.7 / 6% | 60% / 15.5 / 3% | 95% / 11.0 / 7% | 85% / 22.4 / 4% | no twin |
| core-stale-message-list | 100% / 2.9 / 30% | 40% / 15.0 / 1% | 100% / 2.0 / 50% | 70% / 14.4 / 3% | no twin |
| core-noisy-lost-update | 80% / 17.2 / 4% | 50% / 22.8 / 1% | 100% / 6.5 / 11% | 90% / 17.4 / 4% | no twin |
| core-approval-revoked | 100% / 4.2 / 20% | 45% / 13.1 / 1% | 100% / 3.1 / 39% | 65% / 11.2 / 2% | no twin |
| core-cancel-lost-effect | 100% / 3.5 / 18% | 15% / 25.7 / 0% | 100% / 2.9 / 41% | 30% / 20.7 / 1% | no twin |
| core-early-signal-fan-in | 100% / 1.4 / 63% | 100% / 1.5 / 67% | 100% / 1.4 / 62% | 100% / 1.2 / 67% | no twin |
| core-duplicate-memory | 100% / 1.8 / 37% | 65% / 10.6 / 3% | 100% / 1.4 / 63% | 95% / 12.7 / 6% | no twin |

| strategy | entries found (any exploration) | mean found rate | mean first | twin FP |
|---|---|---|---|---|
| pct-d2 | 14/14 | 99% | 4.3 | 0/0 |
| pct-d2-k100 | 14/14 | 64% | 11.4 | 0/0 |
| pct-d3 | 14/14 | 100% | 2.9 | 0/0 |
| pct-d3-k100 | 14/14 | 83% | 11.5 | 0/0 |
