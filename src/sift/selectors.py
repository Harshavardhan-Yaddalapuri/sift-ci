"""Selection strategies.

Every selector answers the same question: given a change, which tests should
run, and why? Each returns ``{test: reason}`` where ``test`` is a pytest node
id or a test file path (meaning every test in that file). Keeping reasons
lets ``sift explain`` show a reviewer exactly why a test was picked, which is
what makes a skipped test something people are willing to trust.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from typing import Callable, Protocol

from .changes import ChangeSet, FileChange, statement_starts
from .coverage_map import CoverageMap
from .graph import ImportGraph, is_test_file
from .history import History


def test_file_of(nodeid: str) -> str:
    return nodeid.split("::", 1)[0]


@dataclass
class Context:
    change: ChangeSet
    graph: ImportGraph
    cmap: CoverageMap | None = None
    history: History | None = None
    # Maps a base-commit line to the map's commit for one file (None = unknown).
    translator: Callable[[str], Callable[[int], int | None]] | None = None
    universe: list[str] = field(default_factory=list)
    # Source of a file at the diff base (old side), for statement-level line mapping.
    source_of: Callable[[str], str | None] | None = None

    def __post_init__(self):
        if not self.universe and self.cmap is not None:
            self.universe = list(self.cmap.tests)
        self._by_file: dict[str, list[str]] = {}
        for t in self.universe:
            self._by_file.setdefault(test_file_of(t), []).append(t)

    def tests_in_file(self, path: str) -> list[str]:
        return self._by_file.get(path, [])

    def py_changes(self) -> list[FileChange]:
        return [f for f in self.change.files if f.any_path.endswith(".py")]


class Selector(Protocol):
    name: str

    def select(self, ctx: Context) -> dict[str, str]: ...


class AllTests:
    name = "all"

    def select(self, ctx):
        return {t: "full run" for t in ctx.universe}


class RandomSelector:
    """Baseline: a random fraction of the suite. Any real strategy must beat
    this at the same budget or it is not earning its complexity."""

    name = "random"

    def __init__(self, fraction: float, seed: int = 0):
        self.fraction, self.seed = fraction, seed

    def select(self, ctx):
        rng = random.Random(f"{self.seed}:{ctx.change.head}")
        k = max(1, round(self.fraction * len(ctx.universe)))
        return {t: "random sample" for t in rng.sample(ctx.universe, min(k, len(ctx.universe)))}


class ImportGraphSelector:
    """Every test file that transitively imports a changed module."""

    name = "import-graph"

    def select(self, ctx):
        changed = [f.any_path for f in ctx.py_changes()]
        out: dict[str, str] = {}
        for tf, dist in ctx.graph.affected_test_files(changed).items():
            out[tf] = "changed test file" if dist == 0 else f"imports changed code ({dist} hop{'s' if dist > 1 else ''})"
        return out


class CoverageSelector:
    """Tests that executed a changed line in the last recorded full run.

    Falls back, per file, to coarser evidence when line data cannot be
    trusted: import-time lines and stale lines widen to every test touching
    the file; files the map has never seen fall back to the import graph.
    """

    name = "coverage"

    def __init__(self, context_lines: int = 1):
        self.context_lines = context_lines

    def select(self, ctx):
        cmap = ctx.cmap
        if cmap is None:
            return ImportGraphSelector().select(ctx)
        out: dict[str, str] = {}
        unknown: list[str] = []
        for fc in ctx.py_changes():
            path = fc.old_path or fc.path
            if is_test_file(fc.any_path):
                # Changed or new test file: run all of it (new tests are not in the map).
                out[fc.any_path] = "changed test file"
                continue
            if fc.status == "A" or not cmap.knows_file(path):
                unknown.append(fc.any_path)
                continue
            translate = ctx.translator(path) if ctx.translator else (lambda ln: ln)
            widen_reason = None
            hit: set[str] = set()
            import_time = cmap.import_time.get(path, set())
            touched = fc.touched_old_lines(self.context_lines)
            src = ctx.source_of(path) if ctx.source_of else None
            if src is not None:
                touched = statement_starts(src, touched)
            for ln in sorted(touched):
                mln = translate(ln)
                if mln is None:
                    widen_reason = "line changed since map was recorded"
                    break
                tests = cmap.tests_for_line(path, mln)
                hit |= tests
                if mln in import_time and not tests:
                    widen_reason = f"import-time line {path}:{ln}"
                    break
            if fc.status == "D":
                widen_reason = "file deleted"
            if widen_reason:
                for t in cmap.tests_for_file(path):
                    out.setdefault(t, widen_reason)
            else:
                for t in hit:
                    out.setdefault(t, f"covers changed line in {path}")
        if unknown:
            g = ImportGraphSelector().select(
                Context(change=ChangeSet(ctx.change.base, ctx.change.head,
                                         [f for f in ctx.change.files if f.any_path in unknown]),
                        graph=ctx.graph, universe=ctx.universe))
            for t, r in g.items():
                out.setdefault(t, f"{r} (file not in coverage map)")
        return out


class HistorySelector:
    """Tests that have failed before in runs touching the same files."""

    name = "history"

    def __init__(self, min_score: float = 0.05):
        self.min_score = min_score

    def select(self, ctx):
        if ctx.history is None:
            return {}
        paths = [f.any_path for f in ctx.change.files]
        out = {}
        for t in ctx.history.tests_that_cofailed(paths):
            s = max(ctx.history.cofail(p, t) for p in paths)
            if s >= self.min_score:
                out[t] = f"failed before with these files (score {s:.2f})"
        return out


class Union:
    def __init__(self, *selectors, name: str | None = None):
        self.selectors = selectors
        self.name = name or "+".join(s.name for s in selectors)

    def select(self, ctx):
        out: dict[str, str] = {}
        for s in self.selectors:
            for t, r in s.select(ctx).items():
                out.setdefault(t, r)
        return out


def expand(selection: dict[str, str], ctx: Context) -> dict[str, str]:
    """Expand file-level entries into node ids known to the universe.

    The file entry itself is always kept. The universe comes from the last
    recorded run, so it cannot contain tests added by this change; dropping
    the file entry would silently deselect exactly the new tests that were
    written for the change. (The replay evaluation caught this.)
    """
    out: dict[str, str] = {}
    for t, r in selection.items():
        out.setdefault(t, r)
        if "::" not in t:
            for i in ctx.tests_in_file(t):
                out.setdefault(i, r)
    return out
