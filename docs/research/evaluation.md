# Evaluating CityQuery AI

Use CityQuery for supervised research. A valid query can still answer the wrong question, and the assistant can misinterpret a correct table. The results below are historical engineering checks from December 2026. Each applies to the build and sample reviewed at the time. There is no single accuracy estimate for the published branch.

## What the checks establish

| Check | Observations | Limits |
| --- | --- | --- |
| Automated regression, December 28 execution-loop review | Pytest recorded 1,465 passes and 47 skips. The frontend suite recorded 183 passes across 24 files. A separate local-data selection recorded 60 passes and overlapped the full suite. | The default suite includes synthetic inputs, scripted model replies and simulated failures. Skips include opt-in integrations. These counts measure code behavior under test. |
| Independent numerical checks | Investigators recomputed 311 counts by creation date, closed shares within the same cohort, HPD totals by issue date, station-day weather measures and passenger-weighted transit indicators. The housing panel check reconstructs denominators from source files and uses NumPy to check correlations and regression residuals. | These checks test selected scopes and equations. A correct statistic does not establish causality or justify a recommendation. |
| Timetable validation, December 23 | Of 37 requests, 31 returned routes and six had expected empty results. A separate reader checked 99 ride legs across 81 alternatives against the original GTFS archives. Enumeration matched 23 earliest direct arrivals and five no-direct-service cases. | Checks of multi-leg feasibility, transfer timing, walking geometry and totals do not establish global optimality, street accessibility or real-time availability. The fixtures depend on that service calendar. |
| Browser acceptance | Chromium replayed saved replies at 390 and 1,280 px. The December 28 review checked tables, charts, print layout and overflow, alongside 13 groups of bilingual narrow-screen interactions. No page-wide horizontal overflow or script errors were recorded in those replays. | Replays reuse responses. Multiple views can show the same turn. Display checks cannot establish whether the answer or the model's choice of method was correct. |

Start with the [execution-loop tests](../../tests/test_research_loop.py) and [trip resumption tests](../../tests/test_trip_resume.py). The [panel check](../../tests/test_association_sources.py) and [timetable validation](../../scripts/validate_transit.py) require separately acquired, compatible local data. Historical artifacts include private interaction records and licensed inputs. Only aggregate findings are included here. Historical evaluation utilities can invoke paid services or depend on private files. They are outside the normal test workflow.

## Historical DeepSeek experiments

Reviewers judged each user turn by the answer and the visible primary table, chart or card. **Complete** means correct and useful for the requested scope. **Partial** preserves useful work despite a material gap or error. **Clarify** means essential information was missing. **Failed** covers misleading advice, a lost constraint or a missing core result. These were engineering judgments on targeted tasks. Turns in a conversation depend on preceding answers.

### Four settings on the same eight turns

On December 24, each setting ran the same seven investigations once on the same build before later fixes. Adaptive escalated once. The sample is too small to rank the settings generally.

| Setting | Complete | Partial | Clarify | Failed |
| --- | ---: | ---: | ---: | ---: |
| Fast | 6 | 1 | 1 | 0 |
| Thinking | 3 | 3 | 0 | 2 |
| Deep | 5 | 1 | 1 | 1 |
| Adaptive | 6 | 1 | 1 | 0 |

On a separate bilingual set after a revision that day, Fast delivered 16 complete answers in 26 turns, with six partial answers, one necessary clarification and three failures. One recommendation reversed the walking comparison despite a successful execution status.

### Repeated tasks and previously unseen tasks

The December 26 review reused a December 24 Fast baseline. The repeated set informed development, so performance on it is susceptible to familiarity. The two unseen sets were independently prepared and fixed before use. They differed in difficulty and composition. Each ran once on its respective build.

| Fast build and sample | Turns | Complete | Partial | Clarify | Failed |
| --- | ---: | ---: | ---: | ---: | ---: |
| December 24 baseline, 12 conversations | 29 | 20 | 5 | 1 | 3 |
| December 26 candidate D, same questions | 29 | 27 | 1 | 1 | 0 |
| December 26 candidate D, unseen, 9 conversations | 17 | 9 | 4 | 1 | 3 |
| December 26 after a punctuation fix, same questions | 29 | 26 | 2 | 1 | 0 |
| December 26 after that fix, separate unseen set, 8 conversations | 13 | 9 | 3 | 0 | 1 |

On the repeated set, changes to metric selection helped replace stale count tables when users asked for daily averages or shares. New tasks still exposed errors in geography after switching topics, units and ranking. Variation across live runs limits attribution to individual edits.

## Later execution-loop review

On December 28, 101 Fast turns across several development builds ended with 54 success, 26 partial, eight clarification and 13 no-progress statuses. These are **internal stop reasons**. The last five-turn spot check produced two success and three partial statuses. Reviewers verified six resumptions against actual timetable results. Some weather investigations remained descriptive, and the model chose different methods across runs. The earlier four-setting comparison and unseen-task scores cannot be carried forward to this revision.

Before relying on a result, check the geography, coverage window, units, denominator and requested comparisons against the displayed evidence. Treat a gap in coverage separately from a measured zero. Review unfinished measures even when a fluent answer is available.

## Known opt-in regression

The historical `areas` case in [the private-edition integration suite](../../tests/test_phase2d_database.py) expects a written borough comparison alongside housing evidence. With the Chinese term “挂牌价”, the renderer's disclosure rule can suppress the comparison in the answer even when the local table is present. The case failed both before and after replacing hardcoded commercial expectations with independent local reads. A diagnostic using an explicit reference to rental prices produced the comparison. The original case and its text requirement remain in the suite. It is skipped by the default source-only run.
