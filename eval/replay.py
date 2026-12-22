"""Collect a replay dataset from a real repository's history.

For each of the last N first-parent commits on main that changed Python
source (each one is a merged PR, i.e. a realistic unit of change):

1. check out the parent P and do a recording full run -> coverage map at P
   (what CI on main would have produced just before the PR merged);
2. check out C and do a plain full run -> baseline outcomes (pre-existing
   failures are excluded from ground truth);
3. inject K single-line faults into lines C changed; for each, run the full
   suite and record which tests fail. That set is the ground truth a
   selector must catch.

The selector-facing change for a mutant is the real diff P -> (C + fault),
exactly what a PR build would see.

Usage:
    python -m eval.replay --repo ../click --python ../venv/bin/python \
        --commits 80 --mutants 6 --workers 4 --out eval/data/click
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import multiprocessing as mp
import os
import pickle
import random
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from sift import changes as ch  # noqa: E402
from sift.graph import ImportGraph, is_test_file  # noqa: E402

from eval.mutate import mutants  # noqa: E402

_WT: str | None = None
_CFG: dict = {}


def run_pytest(wt: str, extra: list[str], timeout: int) -> tuple[dict | None, str]:
    with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as f:
        res_path = f.name
    env = dict(os.environ, PYTHONPATH=str(Path(wt) / "src"), PYTHONDONTWRITEBYTECODE="1")
    cmd = [_CFG["python"], "-m", "pytest", "-q", "-p", "no:cacheprovider", f"--sift-results={res_path}", *_CFG.get("pytest_args", []), *extra]
    try:
        p = subprocess.run(cmd, cwd=wt, env=env, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return None, "timeout"
    try:
        data = json.loads(Path(res_path).read_text())
    except (OSError, json.JSONDecodeError):
        return None, f"no-results (exit {p.returncode})"
    finally:
        Path(res_path).unlink(missing_ok=True)
    if p.returncode in (2, 3, 4) or not data["outcomes"]:
        tail = (p.stdout + p.stderr).strip().splitlines()[-3:]
        return None, f"pytest exit {p.returncode}: {' | '.join(tail)[:300]}"
    return data, "ok"


def _init(queue):
    global _WT
    _WT = queue.get()


def process(args):
    commit, parent, idx = args
    wt, out = _WT, Path(_CFG["out"])
    rng = random.Random(f"{_CFG['seed']}:{commit}")
    t0 = time.time()
    git = lambda *a: ch.git(wt, *a)  # noqa: E731
    try:
        git("checkout", "-q", "--force", "--detach", parent)
        git("clean", "-qfdx", "-e", ".sift")
        map_path = out / "maps" / f"{parent}.json"
        if not map_path.exists() or not json.loads(map_path.read_text()).get("tests"):
            data, status = run_pytest(wt, [f"--sift-record={map_path}"], timeout=600)
            if data is None:
                return {"commit": commit, "skipped": f"map run failed: {status}"}
        git("checkout", "-q", "--force", "--detach", commit)
        git("clean", "-qfdx")
        base, status = run_pytest(wt, [], timeout=300)
        if base is None:
            return {"commit": commit, "skipped": f"baseline failed: {status}"}
        base_failed = {t for t, o in base["outcomes"].items() if o == "failed"}
        graph = ImportGraph.build(wt)
        (out / "graphs" / f"{commit}.pkl").write_bytes(pickle.dumps(graph))

        change = ch.diff(wt, parent, commit)
        targets = [f for f in change.files
                   if f.path.endswith(".py") and f.path.startswith("src/") and not is_test_file(f.path) and f.new_lines]
        pool = []
        for f in targets:
            src = (Path(wt) / f.path).read_text()
            pool.extend(mutants(f.path, src, f.new_lines, k=_CFG["mutants"], rng=rng))
        rng.shuffle(pool)
        records = []
        for m in pool[: _CFG["mutants"]]:
            target = Path(wt) / m.path
            original = target.read_text()
            target.write_text(m.source)
            try:
                mchange = ch.diff(wt, parent, "WORKTREE")
                res, status = run_pytest(wt, [], timeout=300)
            finally:
                target.write_text(original)
            rec = {
                "commit": commit, "parent": parent, "order": idx,
                "mutant": {"path": m.path, "line": m.line, "kind": m.kind, "before": m.before, "after": m.after},
                "change": [dataclasses.asdict(f) | {k: sorted(getattr(f, k)) for k in ("old_lines", "insert_after", "new_lines")}
                           for f in mchange.files],
                "status": status,
            }
            if res is not None:
                rec["failed"] = sorted({t for t, o in res["outcomes"].items() if o == "failed"} - base_failed)
                rec["ran"] = len(res["outcomes"])
            records.append(rec)
        meta = {"commit": commit, "parent": parent, "order": idx, "baseline_failed": sorted(base_failed),
                "durations": base["durations"], "n_mutants": len(records), "seconds": round(time.time() - t0, 1)}
        return {"commit": commit, "meta": meta, "records": records}
    except subprocess.CalledProcessError as e:
        return {"commit": commit, "skipped": f"git error: {e.stderr.strip()[:200]}"}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", required=True)
    ap.add_argument("--python", required=True)
    ap.add_argument("--ref", default="HEAD")
    ap.add_argument("--path", default="src", help="only commits touching this path")
    ap.add_argument("--commits", type=int, default=80)
    ap.add_argument("--mutants", type=int, default=6)
    ap.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) - 1))
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--out", required=True)
    ap.add_argument("--pytest-arg", action="append", default=[],
                    help="extra pytest argument, e.g. -W=ignore::DeprecationWarning for old commits under new pytest")
    a = ap.parse_args(argv)

    out = Path(a.out)
    for d in ("maps", "graphs"):
        (out / d).mkdir(parents=True, exist_ok=True)
    repo = Path(a.repo).resolve()
    log = ch.git(repo, "log", "--first-parent", "--format=%H %P", "-n", str(a.commits), a.ref, "--", a.path)
    pairs = []
    for line in log.splitlines():
        parts = line.split()
        if len(parts) >= 2:
            pairs.append((parts[0], parts[1]))
    pairs.reverse()  # oldest first: "order" is chronological
    jobs = [(c, p, i) for i, (c, p) in enumerate(pairs)]

    done = set()
    results_path = out / "records.jsonl"
    meta_path = out / "commits.jsonl"
    if meta_path.exists():
        # Commits skipped earlier are retried (e.g. after adding --pytest-arg).
        done = {d["commit"] for d in map(json.loads, filter(str.strip, meta_path.read_text().splitlines()))
                if "skipped" not in d}
    jobs = [j for j in jobs if j[0] not in done]

    wts = []
    for i in range(a.workers):
        wt = out / f".wt{i}"
        if not wt.exists():
            ch.git(repo, "worktree", "add", "-q", "--detach", str(wt.resolve()), a.ref)
        wts.append(str(wt.resolve()))
    _CFG.update(python=a.python, out=str(out.resolve()), mutants=a.mutants, seed=a.seed, pytest_args=a.pytest_arg)
    q = mp.Manager().Queue()
    for w in wts:
        q.put(w)
    print(f"{len(jobs)} commits to process with {a.workers} workers", flush=True)
    ctx = mp.get_context("fork")
    with ctx.Pool(a.workers, initializer=_init, initargs=(q,)) as pool:
        for n, r in enumerate(pool.imap_unordered(process, jobs), 1):
            if "skipped" in r:
                print(f"[{n}/{len(jobs)}] {r['commit'][:10]} skipped: {r['skipped']}", flush=True)
                with meta_path.open("a") as f:
                    f.write(json.dumps({"commit": r["commit"], "skipped": r["skipped"]}) + "\n")
                continue
            with results_path.open("a") as f:
                for rec in r["records"]:
                    f.write(json.dumps(rec) + "\n")
            with meta_path.open("a") as f:
                f.write(json.dumps(r["meta"]) + "\n")
            m = r["meta"]
            caught = sum(1 for x in r["records"] if x.get("failed"))
            print(f"[{n}/{len(jobs)}] {m['commit'][:10]} mutants={m['n_mutants']} detectable={caught} {m['seconds']}s", flush=True)


if __name__ == "__main__":
    main()
