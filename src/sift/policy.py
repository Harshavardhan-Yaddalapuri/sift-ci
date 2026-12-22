"""Safety policy: when *not* to trust the selector.

Selection is a bet that the skipped tests would have passed. The policy
decides which bets are worth making. It is deliberately separate from the
selectors so that the risk rules are readable in one place, configurable per
repo, and testable without any model.

Order of rules (first match wins for the mode):

1. Change touches something no selector can reason about (dependency pins,
   test config, CI config, packaging, non-Python files inside the package)
   -> full run.
2. Change is too large (> ``max_files``) -> full run. Big changes are rare,
   risky, and where selection saves the least relative to the risk.
3. Coverage map missing or older than ``max_map_age`` commits -> degrade to
   the import graph rather than a full run: still safe, still cheaper.
4. Docs-only change -> run nothing.
5. Otherwise run the selector's choice plus the always-run set: changed test
   files, tests that failed on the last run (so a red build cannot turn
   green by being skipped), and a configured smoke set.

Independently of all this, ``full_run_every`` forces a full run on every Nth
run of the main branch. That is what bounds the damage of a missed failure:
it is caught within N merges, and it refreshes the coverage map.
"""

from __future__ import annotations

import fnmatch
from dataclasses import dataclass, field

from .changes import ChangeSet
from .graph import is_test_file

DEFAULT_FULL_RUN = [
    "pyproject.toml", "setup.py", "setup.cfg", "requirements*.txt", "requirements/*",
    "*.lock", "uv.lock", "poetry.lock", "Pipfile*", "tox.ini", "noxfile.py", "pytest.ini",
    "conftest.py", ".github/workflows/*", "MANIFEST.in",
]
DEFAULT_IGNORE = ["*.md", "*.rst", "docs/*", "LICENSE*", ".gitignore", "*.txt.example", "CHANGES*", "AUTHORS*"]


@dataclass
class Policy:
    full_run_patterns: list[str] = field(default_factory=lambda: list(DEFAULT_FULL_RUN))
    ignore_patterns: list[str] = field(default_factory=lambda: list(DEFAULT_IGNORE))
    source_globs: list[str] = field(default_factory=lambda: ["*.py"])
    max_files: int = 40
    max_map_age: int = 50
    full_run_every: int = 20
    smoke: list[str] = field(default_factory=list)

    @staticmethod
    def _match(path: str, patterns: list[str]) -> bool:
        name = path.rsplit("/", 1)[-1]
        return any(fnmatch.fnmatch(path, p) or fnmatch.fnmatch(name, p) for p in patterns)

    def classify(self, change: ChangeSet, map_age: int | None) -> tuple[str, str]:
        """Return (mode, reason). mode is full | graph | none | select."""
        paths = change.paths
        for p in paths:
            if self._match(p, self.full_run_patterns):
                return "full", f"{p} affects every test (config, dependencies or CI)"
        if len(paths) > self.max_files:
            return "full", f"{len(paths)} files changed (limit {self.max_files})"
        relevant = [p for p in paths if not self._match(p, self.ignore_patterns)]
        if not relevant:
            return "none", "only docs or ignored files changed"
        for p in relevant:
            if not self._match(p, self.source_globs):
                return "full", f"{p} is not Python; no selector can trace what reads it"
        if map_age is None:
            return "graph", "no coverage map; using the import graph"
        if map_age > self.max_map_age:
            return "graph", f"coverage map is {map_age} commits old (limit {self.max_map_age})"
        return "select", "selector"

    def always_run(self, change: ChangeSet, last_failed: set[str]) -> dict[str, str]:
        out = {}
        for f in change.files:
            if f.path and is_test_file(f.path):
                out[f.path] = "changed test file"
        for t in last_failed:
            out.setdefault(t, "failed on the last run")
        for t in self.smoke:
            out.setdefault(t, "smoke test")
        return out
