# Results: click, 100 merged PRs, 495 injected bugs

**Headline.** On [pallets/click](https://github.com/pallets/click), line-level
coverage with the safety policy caught **99.4% of bug-introducing changes
while spending 52% of full-suite CI time**. Adding history and the ranker
caught **100% at 65%**. The import graph, which is what most "smart test
selection" scripts use, selected **every test for every change**.

![tradeoff](../eval/results/click/tradeoff.svg)

## Setup

| | |
|---|---|
| Target | pallets/click, the last 100 first-parent commits on `main` that touched `src/` (merged PRs, July 2025 to December 2026) |
| Suite | ~2,700 tests, about 5 s plain and 14 s with per-test coverage recording |
| Faults | up to 8 single-line AST mutations per PR, placed on lines that PR changed: 495 mutants |
| Ground truth | full test run per mutant, minus tests already failing at the PR's head |
| Usable faults | 349 caught by at least one test. 131 were caught by none (gaps in click's suite, so no selector can be scored on them), 14 broke import, 1 reverted the PR's own edit |
| Split | chronological: the ranker trains on the first 50 PRs (July 2025 to May 2026). **Every strategy is scored on the last 50 PRs** (175 faulty changes) |
| CI time | sum of measured per-test durations for the selected tests, divided by the full suite's sum |

Reproduce with `eval/replay.py`, then `eval/evaluate.py`, then `eval/report.py`
(see the README). Collecting the data takes about 40 minutes on 4 cores.

## Strategies

"Caught" means the PR build would still have gone red: at least one failing
test was selected.

| Strategy | Faulty changes caught | Failing tests caught | Tests run | CI time (mean) | CI time (p50 / p90) |
|---|---:|---:|---:|---:|---:|
| all tests | 100.0% | 100.0% | 100.0% | 100.0% | 100.0% / 100.0% |
| import graph | 100.0% | 100.0% | 100.0% | 100.0% | 100.0% / 100.0% |
| coverage (file) | 99.4% | 99.4% | 58.6% | 51.0% | 53.8% / 77.4% |
| coverage (line) | 99.4% | 98.9% | 55.7% | 49.7% | 51.6% / 87.4% |
| history only | 81.7% | 70.2% | 58.4% | 50.3% | 53.8% / 68.6% |
| ranker | 55.4% | 39.3% | 37.8% | 36.6% | 41.6% / 70.0% |
| ranker + changed test files | 95.4% | 91.6% | 43.3% | 39.7% | 44.7% / 74.2% |
| coverage + ranker | 99.4% | 99.2% | 56.7% | 50.4% | 51.6% / 87.4% |
| hybrid (coverage + history + ranker) | 100.0% | 100.0% | 71.1% | 63.3% | 60.7% / 88.6% |
| random, same size as hybrid | 61.1% | 38.0% | 69.7% | 69.2% | 71.9% / 93.3% |
| **sift default (policy + coverage)** | **99.4%** | **98.9%** | **56.9%** | **52.0%** | 51.6% / 100.0% |
| sift strict (policy + hybrid) | 100.0% | 100.0% | 71.9% | 65.0% | 60.7% / 100.0% |

The policy forced a full run on 28 of the 175 changes (16%), mostly for
`pyproject.toml` (15) and release or nightly workflow files (13). That is why the p90 of both sift rows is 100%. The workflow rule is too coarse: a release workflow can't change test results. Narrowing it to the workflow that runs the tests is the cheapest next win.

## What the numbers say

**1. On click, the import graph is useless.** `click/__init__.py`
re-exports nearly everything, and every test imports `click`. So every
change reaches every test. This is the normal shape of a Python library, and
it's why ADR-001 makes coverage the backbone.

**2. Line coverage gives about 2× fewer test minutes and misses 1 in 175.**
The one miss: a PR added a new function in `_textwrap.py` and called it from
code that `test_echo_via_pager` reaches only through the new call path. No
recorded coverage could have predicted that edge, because it didn't exist yet.
This is the structural blind spot of any coverage-based selector. It's why
main still runs the full suite (ADR-005).

**3. The last 0.6% costs 13 points of CI time.** The hybrid catches that miss
through co-failure history, but it also selects about 15% more tests on every
other PR. Whether that's worth it depends on how expensive a red main is
compared with CI minutes. So it's a flag (`--strategy hybrid`), not the
default. This is the central tradeoff of the project, and the chart makes it
visible.

**4. 28% of catchable bugs were caught *only* by tests added in the same PR.**
97 of 349 faults were caught by no pre-existing test. The rule "always run
changed test files" carries a huge share of the safety. It's also how the
replay found a real bug in sift (below).

**5. The ranker alone is not good enough, and that's informative.** At 55%
it beats random at a similar budget, but it can only score tests that exist
in the map, so it can't see the new tests from finding 4. With the changed-test
rule added, it reaches 95.4% at 40% of CI time: the cheapest operating
point, but below the bar. Its learned weights (standardized) say which signals
carry the information:

| Feature | Weight |
|---|---:|
| covers a changed file | +1.15 |
| co-failure history with the changed files | +0.83 |
| covers a changed line | +0.32 |
| test file itself changed | +0.22 |
| import-graph proximity | −0.16 |
| file-name match (`core.py` ↔ `test_core.py`) | −0.01 |

Name matching, a common heuristic, carries no signal here. Import proximity is
slightly *negative*, because every test is about equally close to everything.

**6. Stale maps degrade gracefully. Line translation helps a little.**

| Map age (PRs behind) | Caught | Failing tests caught (translated / not) | CI time |
|---:|---:|---:|---:|
| 0 | 99.4% | 98.9% / 98.9% | 49.7% |
| 5 | 99.4% | 98.0% / 96.0% | 48.6% |
| 15 | 98.9% | 95.9% / 94.3% | 46.4% |
| 40 | 96.6% | 92.4% / 89.3% | 43.3% |

A map 15 PRs old still catches 98.9% of changes. Translating line numbers
through the intervening diff recovers 2 to 3 points of test recall. That's
measurable but small, because most edits move code by a few lines within
functions that the same tests cover anyway. `max_map_age` defaults to 50.

## Bugs the evaluation found in sift

1. **New tests were silently deselected.** Selections were expanded into node
   ids from the coverage map's test list. The map predates the PR, so tests
   added by the PR were missing and pytest deselected them. Fix: keep the
   file-level entry (`selectors.expand`). Regression test:
   `test_new_test_in_changed_file_is_not_deselected`.
2. **A failed recording wrote an empty map.** When collection failed (a
   deprecation warning promoted to an error on old commits), the plugin
   still wrote a map with zero tests. Every later selection read that as "no
   test covers anything". Fix: write a map only when the session ran
   (exit status 0 or 1).
3. **Multi-line statements matched no test.** coverage.py records a statement
   on its first line only, so an edit to an argument on line 3 of a call
   matched nothing. Fix: map changed lines to the first line of their
   innermost statement (`changes.statement_starts`).

## Threats to validity

- **One repository.** click is a pure-Python library with a fast, in-process
  suite. Services with integration tests, subprocesses or network fixtures
  will show lower coverage precision. The policy and history matter more there.
- **Mutants are not real bugs.** They are single-line and placed on changed
  lines, which favours line-level coverage. Real regressions often sit in
  untouched code that the change interacts with (finding 2 is one).
- **Synthetic history.** Co-failure history here comes from mutants of earlier
  PRs, not real CI failures. Real history is sparser and noisier.
- **CI time is summed test duration.** It leaves out pytest startup and
  collection, which are fixed costs. Wall-clock savings on a 5-second suite are
  small in absolute terms. The ratio is what transfers to large suites.
