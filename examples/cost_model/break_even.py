"""Reproducible Etchplan cost model + break-even chart (experiment E1).

Numbers are derived from MEASURED costs (solves verified by AppWorld's native evaluator; USD
estimated from measured tokens at published gpt-5.5 prices). The model answers: for a task solved
K times, what does it cost to run the agent every time vs. compile once (one agent solve to seed +
one distill) and replay deterministically (zero reasoning) thereafter?

Run: ``uv run python examples/cost_model/break_even.py`` → writes cost_model.json + break_even.svg.
"""

from __future__ import annotations

import json
from pathlib import Path

# Measured anchors (see examples/benchmark_reports/appworld_routine_run_5of5_n5.json + appworld_cross_instance_3of3.json):
AGENT_USD_PER_SOLVE = 0.47          # same-task baseline 5/5 @ $2.35 (cross-instance sources were pricier, ~$0.68)
COMPILE_USD_PER_TEMPLATE = 0.034    # one-time distill: $0.10 / 3 templates
REPLAY_USD = 0.0                    # distilled routines make 0 reasoning calls
K_MAX = 20


def agent_total(k: int) -> float:
    """All-agent: pay the agent every time the task recurs."""
    return k * AGENT_USD_PER_SOLVE


def etch_total(k: int) -> float:
    """Etchplan: one agent solve to seed + one compile, then $0 replays."""
    return AGENT_USD_PER_SOLVE + COMPILE_USD_PER_TEMPLATE + max(k - 1, 0) * REPLAY_USD


def _x(k: int, left: int, plotw: int) -> float:
    return left + (k - 1) / (K_MAX - 1) * plotw


def _y(value: float, ymax: float, top: int, ploth: int) -> float:
    return top + ploth - (value / ymax) * ploth


def render_svg(rows: list[dict], ymax: float) -> str:
    """Hand-render a small two-line SVG chart (explicit colors so it renders on GitHub)."""
    left, top, plotw, ploth = 70, 30, 470, 330
    agent_pts = " ".join(f"{_x(r['k'], left, plotw):.1f},{_y(r['all_agent_usd'], ymax, top, ploth):.1f}" for r in rows)
    etch_pts = " ".join(f"{_x(r['k'], left, plotw):.1f},{_y(r['etchplan_usd'], ymax, top, ploth):.1f}" for r in rows)
    parts = ['<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 720 420" font-family="-apple-system,Segoe UI,Roboto,sans-serif">']
    parts.append('<rect width="720" height="420" fill="#ffffff"/>')
    parts.append('<text x="70" y="20" font-size="15" font-weight="700" fill="#111">Etchplan: cost to solve a recurring task K times</text>')
    # axes
    parts.append(f'<line x1="{left}" y1="{top}" x2="{left}" y2="{top + ploth}" stroke="#888" stroke-width="1"/>')
    parts.append(f'<line x1="{left}" y1="{top + ploth}" x2="{left + plotw}" y2="{top + ploth}" stroke="#888" stroke-width="1"/>')
    for yt in range(0, int(ymax) + 1, 2):
        py = _y(yt, ymax, top, ploth)
        parts.append(f'<line x1="{left}" y1="{py:.1f}" x2="{left + plotw}" y2="{py:.1f}" stroke="#eee" stroke-width="1"/>')
        parts.append(f'<text x="{left - 8}" y="{py + 4:.1f}" font-size="11" text-anchor="end" fill="#555">${yt}</text>')
    for xt in (1, 5, 10, 15, 20):
        px = _x(xt, left, plotw)
        parts.append(f'<text x="{px:.1f}" y="{top + ploth + 18:.1f}" font-size="11" text-anchor="middle" fill="#555">{xt}</text>')
    parts.append(f'<text x="{left + plotw / 2:.0f}" y="{top + ploth + 38:.0f}" font-size="12" text-anchor="middle" fill="#333">times the task recurs (K)</text>')
    # lines
    parts.append(f'<polyline points="{agent_pts}" fill="none" stroke="#d1495b" stroke-width="2.5"/>')
    parts.append(f'<polyline points="{etch_pts}" fill="none" stroke="#2e7d32" stroke-width="2.5"/>')
    # break-even marker: the curves cross almost immediately (~1 reuse), so mark the crossover
    # point and label it rather than drawing a vertical line that would sit on the y-axis.
    be_k = 1 + COMPILE_USD_PER_TEMPLATE / AGENT_USD_PER_SOLVE
    bx, by = _x(be_k, left, plotw), _y(be_k * AGENT_USD_PER_SOLVE, ymax, top, ploth)
    parts.append(f'<circle cx="{bx:.1f}" cy="{by:.1f}" r="4" fill="#111"/>')
    parts.append(f'<text x="{bx + 10:.1f}" y="{by - 6:.1f}" font-size="11" font-weight="600" fill="#111">break-even ≈ {be_k:.2f} reuses</text>')
    # legend
    parts.append(f'<rect x="{left + plotw - 200}" y="{top + 6}" width="190" height="56" fill="#fff" stroke="#ddd"/>')
    parts.append(f'<line x1="{left + plotw - 190}" y1="{top + 24}" x2="{left + plotw - 168}" y2="{top + 24}" stroke="#d1495b" stroke-width="2.5"/>')
    parts.append(f'<text x="{left + plotw - 162}" y="{top + 28}" font-size="12" fill="#333">run the agent every time</text>')
    parts.append(f'<line x1="{left + plotw - 190}" y1="{top + 46}" x2="{left + plotw - 168}" y2="{top + 46}" stroke="#2e7d32" stroke-width="2.5"/>')
    parts.append(f'<text x="{left + plotw - 162}" y="{top + 50}" font-size="12" fill="#333">Etchplan (compile once, $0 replay)</text>')
    parts.append(f'<text x="{left}" y="{top + ploth + 38:.0f}" font-size="10" fill="#999">measured anchors: agent ${AGENT_USD_PER_SOLVE}/solve, compile ${COMPILE_USD_PER_TEMPLATE}/template, replay $0</text>')
    parts.append("</svg>")
    return "\n".join(parts)


def main() -> None:
    rows = [{
        "k": k,
        "all_agent_usd": round(agent_total(k), 4),
        "etchplan_usd": round(etch_total(k), 4),
        "savings_usd": round(agent_total(k) - etch_total(k), 4),
        "speedup_x": round(agent_total(k) / etch_total(k), 2),
    } for k in range(1, K_MAX + 1)]
    model = {
        "provenance": "solves measured (AppWorld native evaluator); USD estimated from measured tokens at published gpt-5.5 prices",
        "assumptions": {
            "agent_usd_per_solve": AGENT_USD_PER_SOLVE,
            "compile_usd_per_template": COMPILE_USD_PER_TEMPLATE,
            "replay_usd": REPLAY_USD,
            "note": "agent rate from same-task baseline 5/5 @ $2.35; cross-instance sources ran pricier (~$0.68/solve); compile is one-time per template; replay makes zero reasoning calls",
        },
        "break_even_reuses": round(1 + COMPILE_USD_PER_TEMPLATE / AGENT_USD_PER_SOLVE, 3),
        "curve": rows,
    }
    here = Path(__file__).resolve().parent
    (here / "cost_model.json").write_text(json.dumps(model, indent=2), encoding="utf-8")
    ymax = float(int(agent_total(K_MAX)) + 1)
    (here / "break_even.svg").write_text(render_svg(rows, ymax), encoding="utf-8")
    print(f"break-even at K={model['break_even_reuses']} reuses; K=10 -> {rows[9]['speedup_x']}x cheaper; K=20 -> {rows[19]['speedup_x']}x")
    print(f"wrote {here / 'cost_model.json'} and {here / 'break_even.svg'}")


if __name__ == "__main__":
    main()
