20 explorations x up to 50 schedules per cell. Each cell: found rate / mean schedules to first find / per-schedule hit rate (over the schedules run).

| entry | fifo | random | pct-d2 | pct-d3 | pos | dpor | cover | twin FP |
|---|---|---|---|---|---|---|---|---|
| crew-parallel-listeners | 100% / 1.0 / 100% | 100% / 2.5 / 48% | 100% / 1.8 / 51% | 100% / 2.1 / 49% | 100% / 2.7 / 42% | 100% / 14.8 / 48% | 100% / 4.0 / 46% | 0% |
| crew-async-same-agent | 100% / 1.0 / 100% | 100% / 1.0 / 100% | 100% / 1.1 / 95% | 100% / 1.1 / 96% | 100% / 1.1 / 96% | 100% / 1.0 / 81% | 100% / 1.1 / 96% | no twin |
| crew-failed-async-sibling | 100% / 1.0 / 100% | 100% / 1.0 / 100% | 100% / 1.9 / 63% | 100% / 2.4 / 66% | 100% / 1.4 / 66% | 100% / 1.0 / 96% | 100% / 1.4 / 66% | no twin |

| strategy | entries found (any exploration) | mean found rate | mean first | twin FP |
|---|---|---|---|---|
| fifo | 3/3 | 100% | 1.0 | 0/1000 |
| random | 3/3 | 100% | 1.5 | 0/1000 |
| pct-d2 | 3/3 | 100% | 1.6 | 0/1000 |
| pct-d3 | 3/3 | 100% | 1.9 | 0/1000 |
| pos | 3/3 | 100% | 1.7 | 0/1000 |
| dpor | 3/3 | 100% | 5.6 | 0/1000 |
| cover | 3/3 | 100% | 2.1 | 0/1000 |
