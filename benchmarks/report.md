# Measured CityQuery comparison — bounded real snapshot

No extrapolation to millions of rows. [Experiment, parity and plan interpretation](../docs/member3-performance-evaluation.md) · [machine-readable evidence](../docs/evidence/performance.json). Cohorts are nested first 1,000 / 5,000 accepted external keys in the same repeatable-read snapshot. Five measured repetitions per read/config/layout. `N` = normalized; `F` = equivalent flat. Baseline has the time-page and partial spatial indexes; candidate additionally has the agency-leading page index on each layout. No application index change.

### Storage and write tradeoff

Sizes in **KiB** (1,024 bytes), totals exclude owned sequences; heap column is `pg_table_size` including TOAST and relation forks. Write = median client milliseconds to update the same 1,000 conflicting request keys on freshly built equivalent temp relations, five trials. Not ETL wall time.

| Rows | Configuration | N table / index / total | F table / index / total | N / F bytes per request | N / F write ms |
|---:|---|---:|---:|---:|---:|
| 1,000 | baseline | 336 / 312 / 648 | 376 / 256 / 632 | 663.55 / 647.17 | 23.50 / 19.62 |
| 1,000 | candidate | 336 / 368 / 704 | 376 / 312 / 688 | 720.90 / 704.51 | 25.43 / 22.31 |
| 5,000 | baseline | 1,344 / 984 / 2,328 | 1,736 / 1,032 / 2,768 | 476.77 / 566.89 | 25.69 / 21.78 |
| 5,000 | candidate | 1,344 / 1,200 / 2,544 | 1,736 / 1,248 / 2,984 | 521.01 / 611.12 | 30.19 / 27.09 |

Owned sequences: N 24 KiB, F 8 KiB separately. Normalization used **16 KiB more** at 1k, **440 KiB less** at 5k baseline. Three dictionaries and their mandatory indexes have fixed costs; the flat heap repeats labels and source metadata. The comparison is not against a 44-field raw download. At 5k, adding the index cost **216 KiB** per layout and increased median write time. Initial tier-copy times (not ETL) N/F: 33.78/6.12 ms at 1k, 162.98/25.75 ms at 5k. Candidate builds N/F: 1.87/1.53 and 3.17/3.16 ms, respectively.

### Query results

**PostgreSQL execution ms, median** from `EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)`. Not HTTP latency. Match = facts before grouping/LIMIT; return = result rows. For ranges, client elapsed time and representative plan nodes for **every** cell, see `tiers → size → baseline|candidate → queries → name → layouts` in the JSON.

| Cohort | Query | Match / return | N baseline | F baseline | N candidate | F candidate |
|---:|---|---:|---:|---:|---:|---:|
| 1k | q1 unfiltered | 1000 / 100 | .114 | .035 | .183 | .067 |
| 1k | q1 DOT | 21 / 21 | .111 | .070 | .154 | .079 |
| 1k | q1 DOT half interval | 20 / 20 | .112 | .065 | .175 | .068 |
| 1k | q1 NYPD | 844 / 100 | .160 | .064 | .099 | .040 |
| 1k | q2 code/category | 1000 / 56 | .325 | .213 | .537 | .370 |
| 1k | q3 closure | 1000 / 55 | 1.342 | 1.078 | 1.940 | 1.730 |
| 1k | q4 reported area | 1000 / 5 | .165 | .171 | .264 | .276 |
| 1k | q5 local radius | 8 / 8 | .076 | .094 | .049 | .055 |
| 1k | q6 month | 1000 / 2 | .249 | .265 | .321 | .318 |
| 5k | q1 unfiltered | 5000 / 100 | .113 | .037 | .127 | .045 |
| 5k | q1 DOT | 119 / 100 | .326 | .269 | .148 | .081 |
| 5k | q1 DOT half interval | 97 / 97 | .348 | .263 | .132 | .080 |
| 5k | q1 NYPD | 4174 / 100 | .099 | .047 | .107 | .050 |
| 5k | q2 code/category | 5000 / 92 | 1.203 | .946 | 1.141 | .990 |
| 5k | q3 closure | 5000 / 91 | 4.774 | 4.794 | 4.717 | 4.474 |
| 5k | q4 reported area | 5000 / 6 | .697 | .689 | .745 | .687 |
| 5k | q5 local radius | 27 / 27 | .079 | .083 | .081 | .087 |
| 5k | q6 month | 5000 / 2 | .860 | .842 | .853 | .852 |

**Recommendation:** keep the installed time and spatial indexes. The selective DOT case benefits at 5k on the server, not consistently in client elapsed time or at 1k. The broad NYPD control doesn't justify a persistent agency index. No 100k/1M/3M/7.8M timing or full-feed performance claim.
