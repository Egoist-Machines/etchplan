"""Reproducible solve-rate chart from the committed benchmark artifacts.

Reads the compact JSON reports under ``examples/benchmark_reports/`` and renders a horizontal
bar chart of cross-instance / held-out solve rates, with the sample size (solved / total) printed
on every bar. Solve verdicts are MEASURED by each benchmark's native evaluator (AppWorld
``world.evaluate()``, WebArena's native checker); replay is ``$0`` (zero reasoning calls).

This is intentionally small-N: see docs/benchmark-methodology.md for what each number means and
what is / isn't reproducible from this repo.

Run: ``uv run python examples/figures/solve_rates.py`` -> writes solve_rates.json + solve_rates.svg.
"""

from __future__ import annotations

import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPORTS = HERE.parent / "benchmark_reports"

# Each bar: a measured held-out or cross-instance solve rate. `metric` is "heldout" or "cross";
# `files` are summed (so multi-template WebArena shopping is one bar). Held-out is the most
# defensible metric (siblings the repair loop never saw); cross = compile + repair-on-group.
ENTRIES = [
    {"label": "AppWorld, held-out", "sub": "dev · gpt-5.5", "metric": "heldout",
     "files": ["appworld_cross_instance_heldout.json"]},
    {"label": "AppWorld, cross-instance, multi-app", "sub": "dev · gpt-5.5", "metric": "cross",
     "files": ["appworld_cross_instance_multiapp_10of10_dev.json"]},
    {"label": "AppWorld, cross-instance, scaled", "sub": "train n=120 · gpt-5.5", "metric": "cross",
     "files": ["appworld_cross_instance_scaled_n120.json"]},
    {"label": "AppWorld, cross-instance, 2nd model", "sub": "train · gpt-5.4", "metric": "cross",
     "files": ["appworld_cross_instance_breadth_gpt54.json"]},
    {"label": "WebArena, reddit, held-out", "sub": "gpt-5.5", "metric": "heldout",
     "files": ["webarena_cross_instance_reddit_t27_heldout.json"]},
    {"label": "WebArena, shopping/Magento, held-out", "sub": "gpt-5.5", "metric": "heldout",
     "files": ["webarena_cross_instance_shopping_t334_heldout.json",
               "webarena_cross_instance_shopping_t226_heldout.json"]},
]


def _counts(data: dict, metric: str) -> tuple[int, int]:
    """Extract (solved, total) for a metric across the two artifact schemas."""
    compiled = data.get("compiled")
    if isinstance(compiled, dict) and f"{metric}_solved" in compiled:  # AppWorld v2 schema
        return int(compiled[f"{metric}_solved"]), int(compiled[f"{metric}_targets"])
    if f"{metric}_solved" in data:  # WebArena v1 schema (top-level)
        return int(data[f"{metric}_solved"]), int(data[f"{metric}_targets"])
    raise KeyError(f"{metric}_solved not found in {data.get('schema_version', '?')}")


def collect() -> list[dict]:
    rows = []
    for entry in ENTRIES:
        solved = total = 0
        for name in entry["files"]:
            s, t = _counts(json.loads((REPORTS / name).read_text(encoding="utf-8")), entry["metric"])
            solved += s
            total += t
        pct = round(100.0 * solved / total, 1) if total else 0.0
        rows.append({"label": entry["label"], "sub": entry["sub"], "metric": entry["metric"],
                     "solved": solved, "total": total, "pct": pct, "sources": entry["files"]})
    return rows


def render_svg(rows: list[dict]) -> str:
    left, trackw, x0 = 12, 420, 340
    row_h, top = 46, 86
    height = top + len(rows) * row_h + 40
    width = 860
    p = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
         'font-family="-apple-system,Segoe UI,Roboto,sans-serif">']
    p.append(f'<rect width="{width}" height="{height}" fill="#ffffff"/>')
    p.append('<text x="12" y="28" font-size="16" font-weight="700" fill="#111">'
             'Etchplan: cross-instance / held-out solve rates (measured)</text>')
    p.append('<text x="12" y="48" font-size="11" fill="#555">'
             'each bar = solved / total targets, scored by the benchmark&#39;s native evaluator; '
             '$0 deterministic replay</text>')
    p.append('<text x="12" y="64" font-size="11" fill="#999">'
             'held-out = sibling instances the repair loop never saw; cross = compile + repair-on-group. '
             'Small N, see docs/benchmark-methodology.md</text>')
    for i, r in enumerate(rows):
        cy = top + i * row_h
        bar = trackw * r["pct"] / 100.0
        color = "#2e7d32" if r["metric"] == "heldout" else "#1565c0"
        p.append(f'<text x="{left}" y="{cy + 14}" font-size="12" font-weight="600" fill="#222">{r["label"]}</text>')
        p.append(f'<text x="{left}" y="{cy + 29}" font-size="10" fill="#888">{r["sub"]}</text>')
        p.append(f'<rect x="{x0}" y="{cy + 4}" width="{trackw}" height="22" rx="3" fill="#eee"/>')
        p.append(f'<rect x="{x0}" y="{cy + 4}" width="{bar:.1f}" height="22" rx="3" fill="{color}"/>')
        p.append(f'<text x="{x0 + trackw + 6}" y="{cy + 20}" font-size="11" fill="#333">'
                 f'{r["solved"]}/{r["total"]} ({r["pct"]:g}%)</text>')
    legend_y = top + len(rows) * row_h + 18
    p.append(f'<rect x="{x0}" y="{legend_y - 9}" width="11" height="11" fill="#2e7d32"/>')
    p.append(f'<text x="{x0 + 16}" y="{legend_y}" font-size="11" fill="#333">held-out</text>')
    p.append(f'<rect x="{x0 + 90}" y="{legend_y - 9}" width="11" height="11" fill="#1565c0"/>')
    p.append(f'<text x="{x0 + 106}" y="{legend_y}" font-size="11" fill="#333">cross-instance</text>')
    p.append("</svg>")
    return "\n".join(p)


def main() -> None:
    rows = collect()
    (HERE / "solve_rates.json").write_text(
        json.dumps({"provenance": "solves measured by each benchmark's native evaluator; replay $0",
                    "rows": rows}, indent=2) + "\n", encoding="utf-8")
    (HERE / "solve_rates.svg").write_text(render_svg(rows), encoding="utf-8")
    for r in rows:
        print(f"{r['label']:42s} {r['solved']}/{r['total']} ({r['pct']:g}%)")
    print(f"wrote {HERE / 'solve_rates.json'} and {HERE / 'solve_rates.svg'}")


if __name__ == "__main__":
    main()
