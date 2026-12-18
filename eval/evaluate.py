"""Score selection strategies on a replay dataset.

Walks commits in chronological order, so history-based signals and the
ranker only ever see the past (no leakage from the future). The ranker is
trained on the first ``--train-frac`` of commits and every strategy is
scored on the remaining ones, so all rows of the results table compare like
with like.

Metrics, over injected faults that at least one test catches:

* change recall: share of faulty changes where the selection contains at
  least one failing test, i.e. the PR build still goes red. This is the
  number that matters to a developer.
* test recall: share of all failing tests that were selected.
* tests selected / time selected: share of the suite, by count and by
  measured duration.
"""

from __future__ import annotations

import argparse
import json
import pickle
import statistics
import sys
from collections import OrderedDict
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from sift import changes as ch  # noqa: E402
from sift.coverage_map import CoverageMap  # noqa: E402
from sift.history import History  # noqa: E402
from sift.policy import Policy  # noqa: E402
from sift.ranker import Ranker, RankerSelector, featurize  # noqa: E402
from sift.selectors import (  # noqa: E402
    Context, CoverageSelector, HistorySelector, ImportGraphSelector, RandomSelector, Union, expand,
    test_file_of,
)


class Maps:
    def __init__(self, root: Path, size: int = 6):
        self.root, self.size, self.cache = root, size, OrderedDict()

    def get(self, sha: str) -> CoverageMap | None:
        if sha in self.cache:
            self.cache.move_to_end(sha)
            return self.cache[sha]
        p = self.root / f"{sha}.json"
        if not p.exists():
            return None
        m = CoverageMap.load(p)
        self.cache[sha] = m
        if len(self.cache) > self.size:
            self.cache.popitem(last=False)
        return m


def to_changeset(rec) -> ch.ChangeSet:
    files = []
    for f in rec["change"]:
        files.append(ch.FileChange(path=f["path"], old_path=f["old_path"], status=f["status"],
                                   old_lines=set(f["old_lines"]), insert_after=set(f["insert_after"]),
                                   new_lines=set(f["new_lines"])))
    return ch.ChangeSet(base=rec["parent"], head=rec["commit"] + "+mutant", files=files)


def selected_ids(selection: dict[str, str], universe: list[str]) -> set[str]:
    """Resolve node ids and file entries against the tests that exist at C."""
    keys = set(selection)
    out = set()
    for t in universe:
        if t in keys or test_file_of(t) in keys or t.split("[", 1)[0] in keys:
            out.add(t)
    return out


def score(sel: set[str], failed: set[str], durations: dict[str, float]) -> dict:
    total = sum(durations.values()) or 1.0
    return {
        "caught": bool(sel & failed),
        "test_recall": len(sel & failed) / len(failed),
        "frac_tests": len(sel) / max(len(durations), 1),
        "frac_time": sum(durations.get(t, 0.0) for t in sel) / total,
    }


def summarize(rows: list[dict]) -> dict:
    if not rows:
        return {}
    ft = [r["frac_time"] for r in rows]
    return {
        "n": len(rows),
        "change_recall": round(sum(r["caught"] for r in rows) / len(rows), 4),
        "test_recall": round(statistics.mean(r["test_recall"] for r in rows), 4),
        "tests_selected": round(statistics.mean(r["frac_tests"] for r in rows), 4),
        "time_selected": round(statistics.mean(ft), 4),
        "time_selected_p50": round(float(np.percentile(ft, 50)), 4),
        "time_selected_p90": round(float(np.percentile(ft, 90)), 4),
    }


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    ap.add_argument("--repo", required=True, help="the target repo clone (for git diffs between commits)")
    ap.add_argument("--train-frac", type=float, default=0.5)
    ap.add_argument("--target-recall", type=float, default=0.95)
    ap.add_argument("--stale", default="0,5,15,40", help="map ages (in replayed commits) for the staleness study")
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)

    data = Path(a.data)
    metas = [json.loads(l) for l in (data / "commits.jsonl").read_text().splitlines() if l.strip()]
    ok_commits = {m["commit"] for m in metas if "skipped" not in m}
    skipped = [m for m in metas if "skipped" in m and m["commit"] not in ok_commits]
    metas = sorted((m for m in metas if "skipped" not in m), key=lambda m: m["order"])
    recs_by_commit: dict[str, list] = {}
    for l in (data / "records.jsonl").read_text().splitlines():
        if l.strip():
            r = json.loads(l)
            recs_by_commit.setdefault(r["commit"], []).append(r)
    maps = Maps(data / "maps")
    policy = Policy()
    n_train = int(len(metas) * a.train_frac)
    stale_ages = [int(x) for x in a.stale.split(",")]
    parents = [m["parent"] for m in metas]

    history = History()
    train_X, train_y, train_groups = [], [], []
    ranker: Ranker | None = None
    results: dict[str, list[dict]] = {}
    curve_points: list[tuple[np.ndarray, set[int], dict[str, float], list[str], set[str]]] = []
    counts = {"commits": len(metas), "commits_skipped": len(skipped), "mutants": 0, "detectable": 0,
              "undetectable": 0, "broken_import": 0, "policy_full": 0, "policy_none": 0, "test_mutants": 0}
    examples = []

    for i, meta in enumerate(metas):
        recs = recs_by_commit.get(meta["commit"], [])
        graph = pickle.loads((data / "graphs" / f"{meta['commit']}.pkl").read_bytes())
        cmap = maps.get(meta["parent"])
        if cmap is None:
            continue
        durations = meta["durations"]
        universe = sorted(durations)
        is_test = i >= n_train

        if i == n_train:
            X = np.vstack(train_X)
            y = np.concatenate(train_y)
            ranker = Ranker().fit(X, y)
            ranker.calibrate_threshold(train_groups, a.target_recall)
            print(f"ranker trained on {len(train_groups)} faulty changes, {int(y.sum())} failing pairs; "
                  f"threshold {ranker.threshold:.3f}; weights {ranker.explain()}", flush=True)

        for rec in recs:
            counts["mutants"] += 1
            if rec["status"] != "ok":
                counts["broken_import"] += 1
                continue
            failed = set(rec["failed"])
            change = to_changeset(rec)
            if not failed:
                counts["undetectable"] += 1
                history.record(rec["commit"], change.paths, set())
                continue
            if rec["mutant"]["path"] not in change.paths:
                # The fault reverted the PR's own edit, so the file no longer differs
                # from the base: there is no change to select for.
                counts["reverts_change"] = counts.get("reverts_change", 0) + 1
                continue
            counts["detectable"] += 1
            if not failed & set(cmap.tests):
                counts["caught_only_by_new_tests"] = counts.get("caught_only_by_new_tests", 0) + 1
            src_of = lambda path, b=rec["parent"]: ch.show(a.repo, b, path)  # noqa: E731
            ctx = Context(change=change, graph=graph, cmap=cmap, history=history, source_of=src_of)

            # Training data for the ranker comes from the past only.
            if not is_test:
                tests, X = featurize(ctx)
                y = np.array([t in failed for t in tests], dtype=float)
                train_X.append(X)
                train_y.append(y)
                train_groups.append((X, y))
            else:
                def run(name, selector, c=ctx):
                    sel = selected_ids(expand(selector.select(c), c), universe)
                    results.setdefault(name, []).append(score(sel, failed, durations))
                    return sel

                run("all tests", type("A", (), {"name": "all", "select": lambda self, c: {t: "" for t in universe}})())
                run("import graph", ImportGraphSelector())
                cov = run("coverage (line)", CoverageSelector())
                # File-level coverage: every test touching a changed file.
                filelevel = {t: "file" for f in ctx.py_changes() for t in cmap.tests_for_file(f.old_path or f.path)}
                filelevel.update({f.path: "" for f in ctx.py_changes() if f.path.startswith("tests/")})
                sel = selected_ids(filelevel, universe)
                results.setdefault("coverage (file)", []).append(score(sel, failed, durations))
                run("history only", HistorySelector())
                ranker_sel = run("ranker", RankerSelector(ranker))
                changed_tests = type("CT", (), {"name": "changed-tests",
                                                "select": lambda self, c: policy.always_run(c.change, set())})()
                run("ranker + changed test files", Union(RankerSelector(ranker), changed_tests))
                run("coverage + ranker", Union(CoverageSelector(), RankerSelector(ranker)))
                hybrid = Union(CoverageSelector(), HistorySelector(), RankerSelector(ranker), name="hybrid")
                hyb = run("hybrid (coverage+history+ranker)", hybrid)
                frac = len(hyb) / max(len(universe), 1)
                run("random (same size as hybrid)", RandomSelector(frac, seed=counts["mutants"]))

                # The shipped configuration: policy rules wrap the hybrid selector.
                mode, _ = policy.classify(change, 0)
                if mode == "full":
                    counts["policy_full"] += 1
                    sel = set(universe)
                elif mode == "none":
                    counts["policy_none"] += 1
                    sel = set()
                else:
                    picked = hybrid.select(ctx)
                    for t, r in policy.always_run(change, set()).items():
                        picked.setdefault(t, r)
                    sel = selected_ids(expand(picked, ctx), universe)
                results.setdefault("sift (policy + hybrid)", []).append(score(sel, failed, durations))
                if mode == "select":
                    picked = CoverageSelector().select(ctx)
                    for t, r in policy.always_run(change, set()).items():
                        picked.setdefault(t, r)
                    sel = selected_ids(expand(picked, ctx), universe)
                results.setdefault("sift (policy + coverage)", []).append(score(sel, failed, durations))

                # Ranker tradeoff curve: scores for every test, reused for all thresholds.
                tests, X = featurize(ctx)
                p = ranker.predict(X)
                curve_points.append((p, {j for j, t in enumerate(tests) if t in failed}, durations, tests, failed))

                # Staleness: the same change scored against older maps.
                for age in stale_ages:
                    j = i - age
                    if j < 0:
                        continue
                    old = maps.get(parents[j])
                    if old is None:
                        continue
                    base = rec["parent"]
                    tr = None
                    if old.commit != base:
                        tr = lambda path, o=old.commit, b=base: ch.line_translator(a.repo, b, o, path)
                    sctx = Context(change=change, graph=graph, cmap=old, history=history, translator=tr, source_of=src_of)
                    sel = selected_ids(expand(CoverageSelector().select(sctx), sctx), universe)
                    results.setdefault(f"stale map: coverage, {age} PRs old", []).append(score(sel, failed, durations))
                    # Same old map, but without translating line numbers.
                    sctx2 = Context(change=change, graph=graph, cmap=old, history=history, source_of=src_of)
                    sel = selected_ids(expand(CoverageSelector().select(sctx2), sctx2), universe)
                    results.setdefault(f"stale map, no line translation, {age} PRs old", []).append(
                        score(sel, failed, durations))

            history.record(rec["commit"], change.paths, failed)
        print(f"[{i + 1}/{len(metas)}] {meta['commit'][:10]} {'test' if is_test else 'train'}", flush=True)

    # Tradeoff curve for the ranker alone.
    curve = []
    for thr in [0.99, 0.97, 0.95, 0.9, 0.8, 0.7, 0.6, 0.5, 0.4, 0.3, 0.2, 0.1, 0.05, 0.02, 0.01, 0.005, 0.001]:
        rows = []
        for p, fail_idx, durations, tests, failed in curve_points:
            sel = {tests[j] for j in np.nonzero(p >= thr)[0]}
            rows.append(score(sel, failed, durations))
        s = summarize(rows)
        s["threshold"] = thr
        curve.append(s)

    out = {
        "counts": counts,
        "train_commits": n_train,
        "test_commits": len(metas) - n_train,
        "target_recall": a.target_recall,
        "ranker": {"threshold": ranker.threshold if ranker else None, "weights": ranker.explain() if ranker else None},
        "strategies": {k: summarize(v) for k, v in results.items()},
        "ranker_curve": curve,
    }
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps(out, indent=2))
    if ranker:
        ranker.save(Path(a.out).with_name("model.json"))
    print(json.dumps(out["strategies"], indent=2))


if __name__ == "__main__":
    main()
