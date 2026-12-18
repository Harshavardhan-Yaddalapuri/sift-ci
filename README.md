# sift

**Predictive test selection for pytest: on each pull request, run only the
tests the change needs. The risk is stated as a number, measured on real
history, and bounded by explicit safety rules.**

On the last 100 merged PRs of [pallets/click](https://github.com/pallets/click),
with 495 injected bugs, sift's default configuration caught **99.4% of
bug-introducing changes while spending 52% of full-suite CI time**. The strict
configuration caught **100% at 65%**. The import-graph approach most homegrown
scripts use selected every test for every change.
[Full results →](docs/results.md)

![tradeoff](eval/results/click/tradeoff.svg)

## Why

Faster runners and caching make each test cheaper. Selection runs fewer tests.
The two stack. The catch is that every skipped test is a bet that it would
have passed. sift's design is about making that bet explicit:

- **Evidence, in order of trust:** per-test line coverage from the last full
  run on main, then the static import graph when coverage can't answer, then
  co-failure history and a learned ranker.
- **A policy that knows when not to bet:** dependency, config or CI changes,
  non-Python files in the package, huge diffs, and missing or stale maps all
  widen the selection instead of narrowing it.
- **Explanations:** every selected test carries a reason (`sift explain`).
- **A backstop:** main always runs the full suite, so a miss surfaces within
  one merge, and that run refreshes the map.

The [design doc](docs/design.md) has the architecture and seven decision
records covering the options considered, the choice, and its cost.

## Use it

```bash
pip install -e .

# On main: full run, records the per-test coverage map
pytest --sift-record=.sift/map.json

# On a PR: decide, explain, run
sift explain --base origin/main
sift select  --base origin/main --out .sift/selection.json
pytest --sift-select=.sift/selection.json
```

`sift explain` on a real one-line edit to `format_filename()` in click
(`return filename` became `return str(filename)`):

```
mode:     select
reason:   selector
strategy: coverage
map:      656c391b60 (0 commits behind base)
time:     ~0.0s of 3.8s full run

14 test(s): covers changed line in src/click/utils.py
  tests/test_basic.py::test_file_lazy_mode
  tests/test_basic.py::test_path_option
  tests/test_exceptions/test_FileError.py::test_file_error_surrogates
  ... 11 more
```

That's 14 of about 2,700 tests. The import graph would have run all of them.

A drop-in GitHub Actions workflow is in
[`examples/github-actions.yml`](examples/github-actions.yml). Maps travel
through `actions/cache`, and `restore-keys` returns the newest older map. No
server is involved (ADR-006).

Configuration goes in `pyproject.toml`:

```toml
[tool.sift]
max_files = 40            # bigger diffs run everything
max_map_age = 50          # older maps fall back to the import graph
full_run_every = 20       # periodic full run on PR builds too
full_run_patterns = ["pyproject.toml", "*.lock", "conftest.py", ".github/workflows/tests.yml"]
smoke = ["tests/test_smoke.py"]
```

Strategies: `coverage` (default), `hybrid` (coverage, history and ranker;
strict), `graph`, `ranker`.

## Layout

```
src/sift/
  changes.py        git diff -> changed lines, line translation across commits
  graph.py          static import graph, conftest scoping
  coverage_map.py   per-test line coverage, import-time lines
  history.py        co-failure history (SQLite)
  ranker.py         logistic regression, recall-calibrated threshold
  selectors.py      strategies, each returning {test: reason}
  policy.py         risk rules
  engine.py         change + evidence + policy -> Decision
  pytest_plugin.py  --sift-record / --sift-select / --sift-results
  cli.py            sift select | explain | history
eval/
  mutate.py         single-line AST fault injection on changed lines
  replay.py         replays a repo's merged PRs, ground truth per fault
  evaluate.py       chronological scoring of every strategy
  report.py         tables and the tradeoff chart
docs/
  design.md         architecture and decision records
  results.md        evaluation on click
```

## Reproduce the evaluation

```bash
git clone https://github.com/pallets/click ../click
python -m venv ../venv && ../venv/bin/pip install -e . click
python -m eval.replay   --repo ../click --python ../venv/bin/python \
    --commits 100 --mutants 8 --workers 4 --out eval/data/click \
    --pytest-arg=-W=ignore::DeprecationWarning \
    --pytest-arg=-W=ignore::pytest.PytestRemovedIn10Warning
python -m eval.evaluate --data eval/data/click --repo ../click --out eval/results/click/results.json
python -m eval.report   --results eval/results/click/results.json --out-dir eval/results/click
```

## Tests

```bash
pytest -q
```
