"""sift command line.

    sift select --base origin/main --map .sift/map.json --out .sift/selection.json
    pytest -p sift.pytest_plugin --sift-select .sift/selection.json

    sift explain --base origin/main --map .sift/map.json
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from .coverage_map import CoverageMap
from .engine import decide
from .history import History
from .policy import Policy
from .ranker import Ranker


def _load_policy(path: str | None) -> Policy:
    if not path:
        cfg = Path("pyproject.toml")
        if not cfg.exists():
            return Policy()
        import tomllib

        data = tomllib.loads(cfg.read_text()).get("tool", {}).get("sift", {})
    else:
        import tomllib

        data = tomllib.loads(Path(path).read_text())
    p = Policy()
    for k, v in data.items():
        k = k.replace("-", "_")
        if hasattr(p, k):
            setattr(p, k, v)
    return p


def _decide(args):
    cmap = CoverageMap.load(args.map) if args.map and Path(args.map).exists() else None
    history = History(args.history) if args.history and Path(args.history).exists() else None
    ranker = Ranker.load(args.model) if args.model and Path(args.model).exists() else None
    last_failed = set()
    if cmap:
        last_failed = {t for t, o in cmap.outcomes.items() if o == "failed"}
    run_number = int(args.run_number) if args.run_number else None
    return decide(args.repo, args.base, args.head, cmap=cmap, history=history, ranker=ranker,
                  policy=_load_policy(args.policy), strategy=args.strategy, last_failed=last_failed,
                  run_number=run_number)


def cmd_select(args) -> int:
    d = _decide(args)
    if args.out:
        d.save(args.out)
    n = "all" if d.mode == "full" else len([t for t in d.tests if "::" in t])
    est = "" if d.est_seconds is None or d.full_seconds in (None, 0) else \
        f", ~{d.est_seconds:.1f}s of {d.full_seconds:.1f}s"
    print(f"sift: {d.mode} ({d.reason}); {n} tests{est}", file=sys.stderr)
    if args.format == "json":
        print(json.dumps(d.to_json(), indent=2))
    return 0


def cmd_explain(args) -> int:
    d = _decide(args)
    print(f"mode:     {d.mode}\nreason:   {d.reason}\nstrategy: {d.strategy}")
    if d.map_commit:
        print(f"map:      {d.map_commit[:10]} ({d.map_age} commits behind base)")
    if d.est_seconds is not None and d.full_seconds:
        print(f"time:     ~{d.est_seconds:.1f}s of {d.full_seconds:.1f}s full run")
    by_reason: dict[str, list[str]] = {}
    for t, r in d.tests.items():
        by_reason.setdefault(r, []).append(t)
    for r, ts in sorted(by_reason.items(), key=lambda kv: -len(kv[1])):
        print(f"\n{len(ts)} test(s): {r}")
        for t in sorted(ts)[: args.limit]:
            print(f"  {t}")
        if len(ts) > args.limit:
            print(f"  ... {len(ts) - args.limit} more")
    return 0


def cmd_history(args) -> int:
    """Append one run's failures to the history database."""
    from . import changes as ch

    res = json.loads(Path(args.results).read_text())
    failed = {t for t, o in res["outcomes"].items() if o == "failed"}
    paths = ch.diff(args.repo, args.base, args.head).paths
    Path(args.history).parent.mkdir(parents=True, exist_ok=True)
    History(args.history).record(ch.git(args.repo, "rev-parse", args.head).strip(), paths, failed)
    print(f"sift: recorded {len(failed)} failure(s) against {len(paths)} changed file(s)", file=sys.stderr)
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="sift", description="Predictive test selection for pytest")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, fn in (("select", cmd_select), ("explain", cmd_explain)):
        p = sub.add_parser(name)
        p.add_argument("--repo", default=".")
        p.add_argument("--base", required=True, help="git ref the change is compared against")
        p.add_argument("--head", default="HEAD", help="git ref, or WORKTREE for uncommitted changes")
        p.add_argument("--map", default=".sift/map.json")
        p.add_argument("--history", default=".sift/history.db")
        p.add_argument("--model", default=".sift/model.json")
        p.add_argument("--policy", help="TOML file; defaults to [tool.sift] in pyproject.toml")
        p.add_argument("--strategy", default="coverage", choices=["hybrid", "coverage", "graph", "ranker"])
        p.add_argument("--run-number", default=os.environ.get("GITHUB_RUN_NUMBER"),
                       help="CI run number, for the periodic full run (defaults to $GITHUB_RUN_NUMBER)")
        p.set_defaults(fn=fn)
        if name == "select":
            p.add_argument("--out", default=".sift/selection.json")
            p.add_argument("--format", default="summary", choices=["summary", "json"])
        else:
            p.add_argument("--limit", type=int, default=10)
    h = sub.add_parser("history", help="record a run's failures in the history database")
    h.add_argument("--repo", default=".")
    h.add_argument("--base", required=True)
    h.add_argument("--head", default="HEAD")
    h.add_argument("--results", required=True, help="file written by pytest --sift-results")
    h.add_argument("--history", default=".sift/history.db")
    h.set_defaults(fn=cmd_history)
    args = ap.parse_args(argv)
    if getattr(args, "out", None):
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    return args.fn(args)


if __name__ == "__main__":
    raise SystemExit(main())
