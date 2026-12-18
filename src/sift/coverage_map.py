"""Per-test coverage map: which tests execute which lines.

Recorded by the pytest plugin during a full run (see ``pytest_plugin``) and
stored as one JSON file per commit. Lines are stored per file as
``line -> [test index]`` so a 1,000-test suite over ~10k lines stays a few MB.

Two kinds of lines need special handling:

* **Import-time lines** (``def``/``class`` headers, decorators, module
  constants) run while pytest collects, before any test starts, so coverage
  attributes them to no test. A change there can affect every user of the
  module, so the selector widens to every test that touches the file.
* **Lines that changed since the map was recorded.** When the map is older
  than the diff base, line numbers are translated through the intervening
  diff; lines inside hunks that changed in between have no trustworthy data
  and are also widened to file level.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class CoverageMap:
    commit: str
    tests: list[str]  # index -> pytest nodeid
    durations: dict[str, float] = field(default_factory=dict)
    outcomes: dict[str, str] = field(default_factory=dict)
    lines: dict[str, dict[int, list[int]]] = field(default_factory=dict)  # file -> line -> test idx
    import_time: dict[str, set[int]] = field(default_factory=dict)  # file -> lines run with no test context

    # -- persistence -------------------------------------------------------
    def to_json(self) -> dict:
        return {
            "version": 1,
            "commit": self.commit,
            "tests": self.tests,
            "durations": self.durations,
            "outcomes": self.outcomes,
            "lines": {f: {str(k): v for k, v in m.items()} for f, m in self.lines.items()},
            "import_time": {f: sorted(v) for f, v in self.import_time.items()},
        }

    @classmethod
    def from_json(cls, d: dict) -> "CoverageMap":
        return cls(
            commit=d["commit"],
            tests=d["tests"],
            durations=d.get("durations", {}),
            outcomes=d.get("outcomes", {}),
            lines={f: {int(k): v for k, v in m.items()} for f, m in d["lines"].items()},
            import_time={f: set(v) for f, v in d.get("import_time", {}).items()},
        )

    def save(self, path: str | Path) -> None:
        Path(path).write_text(json.dumps(self.to_json(), separators=(",", ":")))

    @classmethod
    def load(cls, path: str | Path) -> "CoverageMap":
        return cls.from_json(json.loads(Path(path).read_text()))

    # -- queries -----------------------------------------------------------
    def tests_for_file(self, path: str) -> set[str]:
        idx: set[int] = set()
        for ts in self.lines.get(path, {}).values():
            idx.update(ts)
        return {self.tests[i] for i in idx}

    def tests_for_line(self, path: str, line: int) -> set[str]:
        return {self.tests[i] for i in self.lines.get(path, {}).get(line, ())}

    def knows_file(self, path: str) -> bool:
        return path in self.lines or path in self.import_time

    def total_duration(self) -> float:
        return sum(self.durations.values())


def from_coverage_data(data, root: str | Path, commit: str, durations: dict, outcomes: dict) -> CoverageMap:
    """Build a map from a ``coverage.CoverageData`` recorded with per-test contexts."""
    root = Path(root).resolve()
    # Every test that ran, including ones that executed no measured line.
    tests = sorted({c for c in data.measured_contexts() if c} | set(durations))
    index = {t: i for i, t in enumerate(tests)}
    lines: dict[str, dict[int, list[int]]] = {}
    import_time: dict[str, set[int]] = {}
    for abs_file in data.measured_files():
        try:
            rel = Path(abs_file).resolve().relative_to(root).as_posix()
        except ValueError:
            continue  # outside the repo (site-packages etc.)
        by_line = data.contexts_by_lineno(abs_file)
        per_line: dict[int, list[int]] = {}
        for ln, ctxs in by_line.items():
            ids = sorted(index[c] for c in ctxs if c in index)
            if ids:
                per_line[ln] = ids
            if "" in ctxs:
                import_time.setdefault(rel, set()).add(ln)
        lines[rel] = per_line
    return CoverageMap(commit=commit, tests=tests, durations=durations, outcomes=outcomes,
                       lines=lines, import_time=import_time)
