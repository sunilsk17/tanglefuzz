10 explorations x 50 schedules per entry. Oracle only: no history checkers, no invariants.

| entry | units | serial orders run | distinct serial outcomes | resumed runs | oracle found | checkers found | twin FP | seconds |
|---|---|---|---|---|---|---|---|---|
| core-lost-update | 2 | 2/2 | 1 | 0 | 10/10 | 10/10 | 0/500 | 0.4 |
| core-read-skew | 2 | 2/2 | 1 | 0 | 10/10 | 10/10 | 0/500 | 0.5 |
| core-write-skew | 2 | 2/2 | 2 | 0 | 10/10 | 10/10 | 0/500 | 0.4 |
| core-refund-before-cancel | 2 | 2/2 | 2 | 0 | 0/10 | 10/10 | 0/500 | 0.2 |
| core-retry-double-charge | 0 | 1/1 | 1 | 0 | 0/10 | 10/10 | 0/500 | 0.3 |
| core-handoff-race | 2 | 2/2 | 2 | 0 | 10/10 | 10/10 | 0/500 | 0.4 |
| core-resume-duplication | 2 | 2/2 | 2 | 0 | 0/10 | 10/10 | 0/500 | 0.3 |
| core-long-plan-overdraw | 2 | 2/2 | 2 | 0 | 10/10 | 10/10 | 0/500 | 1.3 |
| core-stale-message-list | 2 | 2/2 | 2 | 0 | 10/10 | 10/10 | 0/500 | 0.3 |
| core-noisy-lost-update | 6 | 720/720 | 1 | 0 | 10/10 | 10/10 | 0/500 | 3.4 |
| core-approval-revoked | 2 | 2/2 | 2 | 0 | 10/10 | 10/10 | 0/500 | 0.4 |
| core-cancel-lost-effect | 3 | 6/6 | 2 | 0 | 10/10 | 10/10 | 0/500 | 0.3 |
| core-early-signal-fan-in | 3 | 6/6 | 1 | 4 | 10/10 | 10/10 | 0/500 | 0.5 |
| core-duplicate-memory | 2 | 2/2 | 1 | 0 | 10/10 | 10/10 | 0/500 | 0.4 |

Oracle found 11/14 bugs; twin false positives 0/7000 schedules.

Skipped (no declared outcome or not importable): core-approval-race, core-budget-fan-out, core-tenant-transport-leak, core-session-cache-regression, core-cancel-race
