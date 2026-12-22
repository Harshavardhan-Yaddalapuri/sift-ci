"""Render results.json into a markdown table and an SVG tradeoff chart."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

MAIN = [
    "all tests", "import graph", "coverage (file)", "coverage (line)", "history only", "ranker",
    "ranker + changed test files", "coverage + ranker", "hybrid (coverage+history+ranker)",
    "random (same size as hybrid)", "sift (policy + coverage)", "sift (policy + hybrid)",
]


def pct(x):
    return "n/a" if x is None else f"{100 * x:.1f}%"


def table(strategies: dict, names: list[str]) -> str:
    rows = ["| Strategy | Faulty changes caught | Failing tests caught | Tests run | CI time (mean) | CI time (p50 / p90) |",
            "|---|---:|---:|---:|---:|---:|"]
    for n in names:
        s = strategies.get(n)
        if not s:
            continue
        rows.append(f"| {n} | {pct(s['change_recall'])} | {pct(s['test_recall'])} | {pct(s['tests_selected'])} | "
                    f"{pct(s['time_selected'])} | {pct(s['time_selected_p50'])} / {pct(s['time_selected_p90'])} |")
    return "\n".join(rows)


def svg(results: dict, path: Path) -> None:
    W, H, L, B, T, R = 900, 420, 70, 60, 30, 300
    pw, ph = W - L - R, H - T - B
    xmap = lambda v: L + v * pw  # noqa: E731  (CI time fraction, 0..1)
    ymin = 0.3
    ymap = lambda v: T + (1 - (max(v, ymin) - ymin) / (1 - ymin)) * ph  # noqa: E731
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" font-family="Helvetica,Arial,sans-serif" font-size="12">',
           f'<rect width="{W}" height="{H}" fill="white"/>']
    for i in range(0, 11, 2):
        x = xmap(i / 10)
        out.append(f'<line x1="{x}" y1="{T}" x2="{x}" y2="{T + ph}" stroke="#eee"/>')
        out.append(f'<text x="{x}" y="{T + ph + 18}" text-anchor="middle" fill="#555">{i * 10}%</text>')
    for v in [0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0]:
        y = ymap(v)
        out.append(f'<line x1="{L}" y1="{y}" x2="{L + pw}" y2="{y}" stroke="#eee"/>')
        out.append(f'<text x="{L - 8}" y="{y + 4}" text-anchor="end" fill="#555">{int(v * 100)}%</text>')
    out.append(f'<text x="{L + pw / 2}" y="{H - 15}" text-anchor="middle" fill="#222">Share of full-suite CI time spent (lower is better)</text>')
    out.append(f'<text transform="translate(18 {T + ph / 2}) rotate(-90)" text-anchor="middle" fill="#222">Faulty changes caught (higher is better)</text>')
    curve = sorted((c for c in results["ranker_curve"] if c), key=lambda c: c["time_selected"])
    pts = " ".join(f"{xmap(c['time_selected']):.1f},{ymap(c['change_recall']):.1f}" for c in curve)
    out.append(f'<polyline points="{pts}" fill="none" stroke="#7a7aff" stroke-width="2"/>')
    out.append(f'<text x="{xmap(curve[len(curve) // 2]["time_selected"]) + 6:.1f}" y="{ymap(curve[len(curve) // 2]["change_recall"]) + 16:.1f}" fill="#5555dd">ranker at varying thresholds</text>')
    colors = {"all tests / import graph": ("all tests", "#333"),
              "coverage (line)": ("coverage (line)", "#e0a800"),
              "sift (policy + coverage)": ("sift (policy + coverage)", "#118844"),
              "sift (policy + hybrid)": ("sift (policy + hybrid)", "#0b6bcb"),
              "history only": ("history only", "#aa66cc"),
              "ranker": ("ranker", "#5555dd"),
              "ranker + changed test files": ("ranker + changed test files", "#8888ff"),
              "random (same size as hybrid)": ("random (same size as hybrid)", "#cc3333")}
    lx, ly = L + pw + 30, T + 20
    out.append(f'<rect x="{lx - 10}" y="{ly - 16}" width="{R - 30}" height="{len(colors) * 18 + 12}" fill="white" stroke="#ddd"/>')
    for k, (label, (name, c)) in enumerate(colors.items()):
        s = results["strategies"].get(name)
        if not s:
            continue
        x, y = xmap(s["time_selected"]), ymap(s["change_recall"])
        out.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="5" fill="{c}" fill-opacity="0.85"/>')
        out.append(f'<circle cx="{lx}" cy="{ly + k * 18 - 4}" r="5" fill="{c}"/>')
        out.append(f'<text x="{lx + 10}" y="{ly + k * 18}" fill="#222">{label}: {100 * s["change_recall"]:.1f}% at {100 * s["time_selected"]:.0f}%</text>')
    out.append("</svg>")
    path.write_text("\n".join(out))


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--results", required=True)
    ap.add_argument("--out-dir", required=True)
    a = ap.parse_args(argv)
    res = json.loads(Path(a.results).read_text())
    out = Path(a.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    svg(res, out / "tradeoff.svg")
    s = res["strategies"]
    stale = [k for k in s if k.startswith("stale")]
    (out / "tables.md").write_text(
        "## Strategies\n\n" + table(s, MAIN) + "\n\n## Map staleness\n\n" + table(s, stale) +
        "\n\n## Ranker threshold sweep\n\n| Threshold | Caught | Time |\n|---:|---:|---:|\n" +
        "\n".join(f"| {c['threshold']} | {pct(c['change_recall'])} | {pct(c['time_selected'])} |"
                  for c in res["ranker_curve"] if c) +
        f"\n\nCounts: {json.dumps(res['counts'])}\n\nRanker weights (standardized): {json.dumps(res['ranker']['weights'])}\n")
    print((out / "tables.md").read_text())


if __name__ == "__main__":
    main()
