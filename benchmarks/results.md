# Benchmarks

Machine: `Intel64 Family 6 Model 154 Stepping 3, GenuineIntel`, Python 3.11.9, 2026-12-05 20:26.  Synthetic graphs, seed=42, noise=0.003, real fees (0.25–0.30 %).

Times in **ms**. *Naive* = enumerate every cycle + golden-section sizing. *Pruned* = bound-pruned DFS + closed-form sizing (one-shot, no precomputation). *Watch-list build* = one-off cycle enumeration for the vector engine; *Vector eval* = re-scan of ALL cycles; *Incremental* = graph update + re-scan of only the cycles touching the 1 % of pools that changed (rows = cycles re-evaluated).


## max_hops = 3

| pools | tokens | all cycles | naive | pruned | expanded (pruned) | profitable | watch-list build | vector eval | incremental (rows) |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 100 | 25 | 218 | 19.7 | 1.8 | 411 | 28 | 0.840 | 0.086 | 0.157 (12) |
| 250 | 62 | 516 | 50.6 | 3.3 | 678 | 45 | 1.8 | 0.123 | 0.083 (10) |
| 500 | 125 | 998 | 96.8 | 8.4 | 2,988 | 140 | 4.2 | 0.125 | 0.114 (30) |
| 1,000 | 250 | 1,946 | 186.1 | 9.0 | 4,572 | 185 | 7.3 | 0.139 | 0.099 (56) |
| 2,000 | 500 | 2,450 | 230.9 | 12.8 | 5,787 | 298 | 18.9 | 0.195 | 0.135 (74) |
| 5,000 | 1,250 | 6,594 | — | 20.0 | 57,514 | 828 | 76.5 | 0.400 | 0.206 (184) |
| 10,000 | 2,500 | 11,052 | — | 31.7 | 74,470 | 1,445 | 243.8 | 0.642 | 0.260 (318) |

## max_hops = 4

| pools | tokens | all cycles | naive | pruned | expanded (pruned) | profitable | watch-list build | vector eval | incremental (rows) |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 100 | 25 | 1,434 | 176.6 | 6.7 | 1,749 | 112 | 3.9 | 0.152 | 0.094 (112) |
| 250 | 62 | 3,608 | 421.5 | 14.0 | 3,276 | 241 | 11.2 | 0.236 | 0.098 (114) |
| 500 | 125 | 9,160 | 986.5 | 17.5 | 16,882 | 850 | 25.9 | 0.557 | 0.126 (330) |
| 1,000 | 250 | 21,180 | 2,330.6 | 24.5 | 34,482 | 1,728 | 73.0 | 1.2 | 0.240 (914) |
| 2,000 | 500 | 45,352 | 4,878.6 | 49.4 | 80,450 | 3,969 | 187.6 | 3.3 | 0.427 (1,830) |
| 5,000 | 1,250 | 218,902 | — | 173.9 | 559,708 | 19,440 | 1,001.6 | 29.7 | 1.9 (9,860) |
| 10,000 | 2,500 | 717,394 | — | 535.5 | 1,693,387 | 64,144 | 3,563.3 | 92.0 | 5.5 (26,150) |
