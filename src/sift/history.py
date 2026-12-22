"""CI history: which tests failed when which files changed.

Persisted in SQLite because it is append-only, small, and a CI job can cache
one file between runs; aggregated in memory because selection queries it
thousands of times per decision. The two signals derived from it are:

* ``cofail(file, test)``: how often ``test`` failed in runs that changed
  ``file``, smoothed so one failure does not look like certainty;
* ``fail_rate(test)``: recent failure rate, which also flags flaky tests.

Only failures are stored per test. Run counts per test assume every recorded
run executed the test, which is wrong for selective runs; the error is
conservative (it understates a test's failure rate) and avoids storing a row
for every passing test on every run.
"""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (id INTEGER PRIMARY KEY, commit_sha TEXT, ts REAL);
CREATE TABLE IF NOT EXISTS run_files (run_id INTEGER, path TEXT);
CREATE TABLE IF NOT EXISTS failures (run_id INTEGER, nodeid TEXT);
"""


class History:
    def __init__(self, path: str | Path = ":memory:"):
        self.db = sqlite3.connect(str(path))
        self.db.executescript(SCHEMA)
        self.n_runs = 0
        self.runs_with_file: dict[str, int] = defaultdict(int)
        self.cofail_n: dict[tuple[str, str], int] = defaultdict(int)
        self.fails: dict[str, int] = defaultdict(int)
        self.by_file: dict[str, set[str]] = defaultdict(set)
        self._load()

    def _load(self):
        files_of: dict[int, list[str]] = defaultdict(list)
        for rid, p in self.db.execute("SELECT run_id, path FROM run_files"):
            files_of[rid].append(p)
        failed_of: dict[int, list[str]] = defaultdict(list)
        for rid, t in self.db.execute("SELECT run_id, nodeid FROM failures"):
            failed_of[rid].append(t)
        for (rid,) in self.db.execute("SELECT id FROM runs"):
            self._apply(files_of.get(rid, []), failed_of.get(rid, []))

    def _apply(self, files, failed):
        self.n_runs += 1
        for p in set(files):
            self.runs_with_file[p] += 1
        for t in set(failed):
            self.fails[t] += 1
            for p in set(files):
                self.cofail_n[(p, t)] += 1
                self.by_file[p].add(t)

    def record(self, commit: str, changed_files: list[str], failed: set[str], ts: float = 0.0) -> None:
        cur = self.db.execute("INSERT INTO runs (commit_sha, ts) VALUES (?, ?)", (commit, ts))
        rid = cur.lastrowid
        self.db.executemany("INSERT INTO run_files VALUES (?, ?)", [(rid, p) for p in set(changed_files)])
        self.db.executemany("INSERT INTO failures VALUES (?, ?)", [(rid, t) for t in set(failed)])
        self.db.commit()
        self._apply(changed_files, failed)

    def cofail(self, path: str, test: str, prior: float = 2.0) -> float:
        n = self.runs_with_file.get(path, 0)
        return self.cofail_n.get((path, test), 0) / (n + prior)

    def fail_rate(self, test: str, prior: float = 5.0) -> float:
        return self.fails.get(test, 0) / (self.n_runs + prior)

    def tests_that_cofailed(self, paths: list[str]) -> set[str]:
        out: set[str] = set()
        for p in paths:
            out |= self.by_file.get(p, set())
        return out

    def num_runs(self) -> int:
        return self.n_runs
