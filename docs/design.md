# sift: design

## Problem

CI time grows with the test suite, not with the change. A one-line fix in a
help-text formatter runs the same 2,700 tests as a parser rewrite. Faster
machines and better caching (what Namespace sells) shrink the cost of each
test. Test selection shrinks the *number* of tests. The two approaches stack.

The hard part is not picking fewer tests. It's picking fewer tests without
letting a broken change through. Each skipped test is a bet that it would have
passed. A selector that's wrong 1% of the time quietly ships bugs, and
engineers stop trusting it after the first one. So the design question is:

> **How much CI time can we save at a stated, measured risk, and what bounds
> the damage when we're wrong?**

## Goals and non-goals

Goals
- Run the tests a change needs on PR builds, for Python projects on pytest.
- Make the risk a number that people choose (target change recall) and
  measure (replay evaluation), not something hidden in heuristics.
- Explain every selected test, so a reviewer can see why a test ran or didn't.
- Degrade safely: when evidence is missing or stale, run more tests, never fewer.
- No new service to operate. Fit inside an existing GitHub Actions workflow.

Non-goals
- Replacing the full suite. Main branch still runs everything (see ADR-005).
- Other languages and build systems. Bazel and Pants already know the build
  graph. sift is for the large population of Python repos that have no build
  graph.
- Flaky-test management. sift reads failure history, but quarantining flaky
  tests is a separate problem with different tradeoffs.

## Architecture

```
            ┌──────────────── main branch (full run) ───────────────┐
            │ pytest --sift-record  ──► coverage map @ commit (JSON) │
            │ pytest --sift-results ──► history.db (failures)        │
            └───────────────┬────────────────────────────────────────┘
                            │ actions/cache (key: sift-map-<sha>,
                            │ restore-keys: nearest older map)
            ┌───────────────▼──────── PR build ──────────────────────┐
 git diff ─►│ changes ─► Policy.classify ─► full | none | graph |    │
            │                               select                   │
            │   select: Coverage (∪ History ∪ Ranker) ∪ always-run   │
            │   ─► decision.json (tests + reason for each)           │
            │ pytest --sift-select decision.json                     │
            └────────────────────────────────────────────────────────┘
```

| Module | Responsibility |
|---|---|
| `changes.py` | Parse `git diff -U0` into old-side changed lines, insertion points and new lines. Translate line numbers across commits. |
| `graph.py` | Static import graph from the AST. Reverse reachability from changed modules to test files, with conftest scoping. |
| `coverage_map.py` | Per-test line coverage recorded during a full run. Separates import-time lines. |
| `history.py` | Append-only failure history in SQLite. Co-failure and failure-rate signals. |
| `ranker.py` | Logistic regression over 9 features. The threshold is calibrated to a target recall. |
| `selectors.py` | Interchangeable strategies with a common interface. Each returns `{test: reason}`. |
| `policy.py` | Risk rules: when to run everything, nothing, or fall back to the import graph. |
| `engine.py` | Wires change, evidence and policy into a `Decision`. |
| `pytest_plugin.py` | Records maps and results, and applies a selection. |
| `eval/` | Replays real history with injected faults and scores every strategy. |

## Decisions

Each decision lists the options, what was chosen, and what it costs.

### ADR-001: Coverage as the backbone; import graph as the fallback

**Options.** (a) Static import graph. (b) Per-test dynamic coverage.
(c) Learned model only. (d) Language-level build graph (Bazel or Pants).

**Decision.** Coverage first, and the import graph when coverage can't answer.
History and the ranker are an opt-in strict mode (`--strategy hybrid`).
On click, coverage alone caught 99.4% of faulty changes at 52% of CI time.
The strict mode caught 100% at 65% ([results](results.md)).

**Why.** In a typical Python package almost every test imports the package
`__init__`, which re-exports everything. The import graph therefore selects
most of the suite for most changes: high recall, little saving. Coverage
knows that `test_sub` runs line 6 and `test_add` doesn't. But coverage is
recorded in the past, so it goes stale, and it can't see what a change will
execute for the first time. A model alone can't be trusted until it has
history. Build-graph tools are the most precise option, but adopting one
means migrating the repo onto them. That is not a CI change a team will make
to save minutes.

**Cost.** A recording run on main is about 2× slower than a plain run (14 s vs 6 s on click)
(coverage contexts), and a map takes a few MB per commit in the cache.

### ADR-002: Line-level coverage, with explicit widening rules

Line-level is far more selective than file-level, because one test touches
only a few functions in a 3,000-line `core.py`. It is also wrong in three
known cases, and each one widens to file-level evidence instead of guessing:

1. **Import-time lines** (`def`/`class` headers, decorators, module
   constants) run during collection, so coverage credits them to no test.
   Changing one can affect every user of the module.
2. **Lines that changed between the map's commit and the diff base.** Line
   numbers are translated through the intervening diff. Lines inside hunks
   that changed in between have no trustworthy data.
3. **Pure insertions** have no old-side lines, so their neighbours are used.

Files the map has never seen (new modules) fall back to the import graph.
Changed test files always run in full, because new tests can't be in any map.

### ADR-003: The risk knob is recall, not a probability

The ranker outputs P(fail). Nobody can reason about "threshold 0.07". People
can reason about "catch 95% of breaking changes on the PR, and the rest on
main". `calibrate_threshold` picks the highest threshold that still meets the
target change recall on past data. The evaluation reports the full curve, so
the choice of target is visible and can be changed.

**Why change recall and not test recall.** A PR build only needs one red test
to block the merge. Missing 3 of 4 failing tests still blocks it. Missing all
4 doesn't.

### ADR-004: Logistic regression, not gradient-boosted trees

Positives are rare (a few hundred failing pairs per repo), there are only 9
features, and they are mostly monotone. A linear model trains in
milliseconds with numpy, has no heavy dependencies, and its weights can be
printed and argued about (`sift` reports them). The `Ranker` interface would
accept a GBDT unchanged if a larger history justified one. Class weighting
matters more than model choice here: without it, the model learns that
nothing ever fails and is 99% accurate.

### ADR-005: Safety comes from policy, not from the model

Selection only runs on PR builds. Three rules bound the damage when it's wrong:

- **Run everything when no selector can reason about the change**: dependency
  pins, pytest or tox config, root `conftest.py`, CI files, non-Python files
  inside the package (templates and data files are read at runtime, not
  imported).
- **Degrade, don't fail open**: a missing or too-old map falls back to the
  import graph, not to "run nothing".
- **The full suite still runs on main** after merge (and `full_run_every`
  runs it on every Nth build otherwise). A missed failure therefore surfaces
  within one merge, and that run refreshes the map.

The rules live in one readable class, configured from `[tool.sift]`, and are
testable without a model.

### ADR-006: No server. Maps and history live in the CI cache

A selection service with an API and a database would be the obvious system
design answer, and it's the wrong one at this scale. Every input is already in
the CI job: the diff, the repo and the last map. `actions/cache` with
`restore-keys` returns the nearest older map, and the line translator handles
the gap. A service earns its keep only when there are many repos, maps too
large for cache, or cross-repo history. The `CoverageMap` and `History`
interfaces are where an HTTP-backed store would plug in.

### ADR-007: Evaluate on real history with injected faults

Public CI logs rarely have test-level results, and most real commits break
nothing. A replay of history alone has almost no positive examples. The
harness keeps the *shape* of real changes and injects one fault into the lines
each change touched:

- the real merged PRs from a project's main branch (which files, which lines,
  how big);
- single-line AST mutations such as flipped comparisons, swapped
  `and`/`or`, off-by-one constants and dropped arguments.

Ground truth is a full test run per mutant. This is the standard method in
the test-selection literature. Its known bias: mutants are simpler than real
bugs, and real bugs often sit in lines the PR didn't touch. Both make the
results optimistic for line-level coverage. The staleness study and the
`random` baseline at the same budget are there to keep the comparison honest.

Training is strictly chronological. History and the ranker only see commits
before the one being scored, and every strategy is scored on the same
held-out later commits.

## Failure modes and what happens

| Situation | Behaviour |
|---|---|
| No map in cache (first run, cache evicted) | Import graph, then the full run on main writes a map |
| Map N commits old | Lines translated through the diff. Changed hunks widen to file level. Above `max_map_age`, import graph |
| New module | Import graph for that file |
| New or changed test file | Whole file runs |
| `pyproject.toml`, lockfile, CI or tox config | Full run |
| Template or data file in the package | Full run |
| Dynamic import, plugin entry point, subprocess | Invisible to the graph. Coverage sees in-process code only. History and the ranker partly compensate. The full run on main catches the rest |
| Test failed on the last run | Always re-run, so skipping can't turn a red build green |
| Flaky test | Raises its failure rate, so it's selected more often. That's conservative, but sift doesn't fix flakiness |

## What I would do next

- **Shard-aware selection**: hand the selected set to a duration-balanced
  sharder, so time saved turns into wall-clock time saved.
- **Per-test durations as a cost**: at equal risk, prefer cheap tests
  (a knapsack over the ranker scores).
- **Cross-repo model**: the features carry no repo-specific identifiers, so
  one model could warm-start new repos that have no history yet.
- **Run on remote runners**: a selection decision is a natural input to a
  runner scheduler that sizes the machine to the work.
