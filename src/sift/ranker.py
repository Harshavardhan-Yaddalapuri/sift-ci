"""Learned ranker: P(test fails | change).

Why logistic regression and not gradient-boosted trees: the training set is
small (failures are rare, a few hundred positives at best for one repo), the
features are few and mostly monotone, and a linear model's weights can be
printed and argued about in a design review. The interface would take a GBDT
unchanged if the data ever justified it.

The selection threshold is not hand-picked. ``calibrate_threshold`` chooses
the highest threshold that still catches a target share of failing changes
on the training data, so the knob people set is "recall", not a probability.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from .selectors import Context, CoverageSelector, ImportGraphSelector, expand, test_file_of

FEATURES = [
    "cov_line_hit",      # test executed a changed line
    "cov_file_hit",      # test executed some line of a changed file
    "graph_proximity",   # 1 / (1 + import hops) from a changed module, 0 if unreachable
    "test_changed",      # the test's own file changed
    "name_match",        # changed module name appears in the test file name
    "cofail",            # max smoothed co-failure rate with a changed file
    "fail_rate",         # test's recent failure rate
    "log_change_size",   # log1p(changed lines)
    "log_duration",      # log1p(seconds): slow tests are often integration tests
]


def _tokens(path: str) -> set[str]:
    stem = path.rsplit("/", 1)[-1].removesuffix(".py")
    return {t for t in re.split(r"[_\W]+", stem) if t and t not in {"test", "tests", "init"}}


def featurize(ctx: Context) -> tuple[list[str], np.ndarray]:
    """Feature rows for every test in the universe."""
    tests = list(ctx.universe)
    line_hits = expand(CoverageSelector().select(ctx), ctx) if ctx.cmap else {}
    changed = [f.any_path for f in ctx.change.files]
    changed_py = [f.any_path for f in ctx.py_changes()]
    file_hits: set[str] = set()
    if ctx.cmap:
        for p in changed_py:
            file_hits |= ctx.cmap.tests_for_file(p)
    dist = ctx.graph.distances_from(changed_py)
    changed_set = set(changed)
    change_tokens = set().union(*(_tokens(p) for p in changed_py)) if changed_py else set()
    size = math.log1p(ctx.change.size())
    rows = []
    for t in tests:
        tf = test_file_of(t)
        d = dist.get(tf)
        cof = max((ctx.history.cofail(p, t) for p in changed), default=0.0) if ctx.history else 0.0
        fr = ctx.history.fail_rate(t) if ctx.history else 0.0
        dur = ctx.cmap.durations.get(t, 0.0) if ctx.cmap else 0.0
        rows.append([
            float(t in line_hits and "covers changed line" in line_hits[t]),
            float(t in file_hits),
            0.0 if d is None else 1.0 / (1.0 + d),
            float(tf in changed_set),
            float(bool(change_tokens & _tokens(tf))),
            cof,
            fr,
            size,
            math.log1p(dur),
        ])
    return tests, np.asarray(rows, dtype=float).reshape(len(tests), len(FEATURES))


@dataclass
class Ranker:
    weights: np.ndarray = field(default_factory=lambda: np.zeros(len(FEATURES)))
    bias: float = 0.0
    mean: np.ndarray = field(default_factory=lambda: np.zeros(len(FEATURES)))
    std: np.ndarray = field(default_factory=lambda: np.ones(len(FEATURES)))
    threshold: float = 0.5

    def _z(self, X):
        return (X - self.mean) / self.std

    def predict(self, X: np.ndarray) -> np.ndarray:
        return 1.0 / (1.0 + np.exp(-(self._z(X) @ self.weights + self.bias)))

    def fit(self, X: np.ndarray, y: np.ndarray, l2: float = 1e-2, epochs: int = 400, lr: float = 0.5) -> "Ranker":
        """Class-weighted logistic regression by full-batch gradient descent.

        Failures are typically <1% of (change, test) pairs; without class
        weights the model learns "nothing fails" and is 99% accurate.
        """
        self.mean = X.mean(axis=0)
        self.std = X.std(axis=0) + 1e-9
        Z = self._z(X)
        pos = max(y.sum(), 1.0)
        neg = max(len(y) - y.sum(), 1.0)
        sw = np.where(y > 0, len(y) / (2 * pos), len(y) / (2 * neg))
        w = np.zeros(Z.shape[1])
        b = 0.0
        for _ in range(epochs):
            p = 1.0 / (1.0 + np.exp(-(Z @ w + b)))
            g = sw * (p - y)
            w -= lr * (Z.T @ g / len(y) + l2 * w)
            b -= lr * g.mean()
        self.weights, self.bias = w, b
        return self

    def calibrate_threshold(self, groups: list[tuple[np.ndarray, np.ndarray]], target_recall: float) -> float:
        """Largest threshold at which at least ``target_recall`` of failing
        changes still have one failing test selected.

        A change is "caught" if its highest-scored failing test is above the
        threshold, so the answer is a quantile of those per-change maxima.
        """
        best = []
        for X, y in groups:
            if y.sum() == 0:
                continue
            best.append(float(self.predict(X)[y > 0].max()))
        if not best:
            return self.threshold
        best.sort()
        k = int(math.floor((1 - target_recall) * len(best)))
        self.threshold = max(best[min(k, len(best) - 1)] - 1e-9, 0.0)
        return self.threshold

    def explain(self) -> dict[str, float]:
        return {f: round(float(w), 3) for f, w in zip(FEATURES, self.weights)}

    def save(self, path: str | Path) -> None:
        Path(path).write_text(json.dumps({
            "features": FEATURES, "weights": self.weights.tolist(), "bias": self.bias,
            "mean": self.mean.tolist(), "std": self.std.tolist(), "threshold": self.threshold,
        }, indent=2))

    @classmethod
    def load(cls, path: str | Path) -> "Ranker":
        d = json.loads(Path(path).read_text())
        if d["features"] != FEATURES:
            raise ValueError("model was trained with a different feature set; retrain it")
        return cls(np.array(d["weights"]), d["bias"], np.array(d["mean"]), np.array(d["std"]), d["threshold"])


class RankerSelector:
    name = "ranker"

    def __init__(self, ranker: Ranker, threshold: float | None = None, budget_fraction: float | None = None):
        self.ranker, self.threshold, self.budget_fraction = ranker, threshold, budget_fraction

    def select(self, ctx):
        tests, X = featurize(ctx)
        if not tests:
            return {}
        p = self.ranker.predict(X)
        thr = self.ranker.threshold if self.threshold is None else self.threshold
        order = np.argsort(-p)
        out = {}
        limit = len(tests) if self.budget_fraction is None else max(1, int(self.budget_fraction * len(tests)))
        for i in order[:limit]:
            if p[i] < thr:
                break
            out[tests[i]] = f"predicted failure risk {p[i]:.2f}"
        return out
