"""Glue: change + evidence + policy -> a decision with reasons."""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from . import changes as ch
from .coverage_map import CoverageMap
from .graph import ImportGraph
from .history import History
from .policy import Policy
from .ranker import Ranker, RankerSelector
from .selectors import (
    Context, CoverageSelector, HistorySelector, ImportGraphSelector, Union, expand,
)


@dataclass
class Decision:
    mode: str  # full | select | none
    reason: str
    tests: dict[str, str] = field(default_factory=dict)  # test -> why
    strategy: str = ""
    map_commit: str | None = None
    map_age: int | None = None
    est_seconds: float | None = None
    full_seconds: float | None = None

    def to_json(self) -> dict:
        return {
            "mode": self.mode, "reason": self.reason, "strategy": self.strategy,
            "map_commit": self.map_commit, "map_age": self.map_age,
            "est_seconds": self.est_seconds, "full_seconds": self.full_seconds,
            "tests": sorted(self.tests), "reasons": self.tests,
        }

    def save(self, path: str | Path) -> None:
        Path(path).write_text(json.dumps(self.to_json(), indent=2))


def make_selector(strategy: str, ranker: Ranker | None = None):
    if strategy == "graph":
        return ImportGraphSelector()
    if strategy == "coverage":
        return CoverageSelector()
    if strategy == "ranker":
        if ranker is None:
            raise ValueError("strategy 'ranker' needs a trained model (--model)")
        return RankerSelector(ranker)
    if strategy == "hybrid":
        # Coverage is the precise backbone; history and the ranker add the
        # tests that coverage cannot see (e.g. behaviour reached through
        # data, registries or subprocesses).
        parts = [CoverageSelector(), HistorySelector()]
        if ranker is not None:
            parts.append(RankerSelector(ranker))
        return Union(*parts, name="hybrid")
    raise ValueError(f"unknown strategy {strategy!r}")


def map_age(repo: str | Path, map_commit: str, base: str) -> int | None:
    """Commits between the map and the diff base; None if unrelated."""
    try:
        mb = ch.git(repo, "merge-base", map_commit, base).strip()
        if mb != ch.git(repo, "rev-parse", map_commit).strip():
            return None  # map is not an ancestor of base
        return int(ch.git(repo, "rev-list", "--count", f"{map_commit}..{base}").strip())
    except subprocess.CalledProcessError:
        return None


def decide(
    repo: str | Path,
    base: str,
    head: str = "HEAD",
    cmap: CoverageMap | None = None,
    history: History | None = None,
    ranker: Ranker | None = None,
    policy: Policy | None = None,
    strategy: str = "coverage",
    last_failed: set[str] | None = None,
    change: ch.ChangeSet | None = None,
    graph: ImportGraph | None = None,
    run_number: int | None = None,
) -> Decision:
    policy = policy or Policy()
    change = change or ch.diff(repo, base, head)
    age = map_age(repo, cmap.commit, base) if cmap and cmap.commit else None
    mode, reason = policy.classify(change, age)
    if mode != "full" and run_number and policy.full_run_every and run_number % policy.full_run_every == 0:
        mode, reason = "full", f"periodic full run (every {policy.full_run_every} runs)"
    full_s = cmap.total_duration() if cmap else None
    d = Decision(mode=mode, reason=reason, strategy=strategy,
                 map_commit=cmap.commit if cmap else None, map_age=age, full_seconds=full_s)
    if mode in ("full", "none"):
        if mode == "full":
            d.est_seconds = full_s
        else:
            d.est_seconds = 0.0
        return d

    graph = graph or ImportGraph.build(repo)
    base_sha = ch.git(repo, "rev-parse", base).strip()
    translator = None
    if cmap and cmap.commit and cmap.commit != base_sha:
        translator = lambda path: ch.line_translator(repo, base_sha, cmap.commit, path)
    ctx = Context(change=change, graph=graph, cmap=cmap if mode == "select" else None,
                  history=history, translator=translator,
                  source_of=lambda path: ch.show(repo, base_sha, path))
    selector = ImportGraphSelector() if mode == "graph" else make_selector(strategy, ranker)
    picked = selector.select(ctx)
    for t, r in policy.always_run(change, last_failed or set()).items():
        picked.setdefault(t, r)
    d.mode = "select"
    d.strategy = selector.name
    d.tests = expand(picked, ctx)
    if cmap:
        d.est_seconds = round(sum(cmap.durations.get(t, 0.0) for t in d.tests), 2)
    return d
