# SPDX-License-Identifier: Apache-2.0
"""Benchmark proof report helpers for toy and smoke benchmark workflows."""

from __future__ import annotations

import html as _html
import json
from typing import Any

from etchplan_core.schemas.common import Mutability
from etchplan_core.schemas.pattern import Pattern
from etchplan_core.schemas.trace import Trace
from etchplan_core.schemas.validation import ValidationRun

from etchplan_evals.event_logs import blocker_messages, compile_blocker


def savings_summary(run: ValidationRun) -> dict[str, float | int | str]:
    """Return compact baseline-vs-compiled savings metrics from a validation run."""
    metrics = {metric.name: metric.value for metric in run.metrics}
    if run.measurement_mode == "executed_sandbox_replay":
        basis = "measured by executing the plan over trace-derived replay cases in the sandbox"
    else:
        basis = "ASSUMED from estimator_v0 constants; not a measurement and not a finding"
    return {
        "status": run.status.value,
        "measurement_mode": run.measurement_mode,
        "savings_basis": basis,
        "traces_evaluated": run.traces_evaluated,
        "cost_saved_usd": round(-run.cost_delta, 6),
        "latency_saved_ms": round(-run.latency_delta, 2),
        "tool_calls_saved": round(-run.tool_call_delta, 2),
        "llm_calls_saved": round(-run.llm_call_delta, 2),
        "fallback_rate": run.fallback_rate,
        "baseline_cost_usd": metrics.get("baseline_cost_usd", 0.0),
        "compiled_cost_usd": metrics.get("compiled_cost_usd", 0.0),
    }


# ---------------------------------------------------------------------------
# Live savings report (the surface behind `etch report`).
# These render a Repository.savings_totals() dict into a terminal panel, a one-line statusline,
# an OS-notification message, machine JSON, or a self-contained HTML "report screen". Pure
# functions over the totals dict, so they render the same on a laptop and inside a job.
# ---------------------------------------------------------------------------

REPORT_FORMATS = ("terminal", "statusline", "json", "notify", "html")


def _fmt_usd(value: float | None) -> str:
    """Format a dollar amount, keeping small savings legible."""
    amount = float(value or 0.0)
    if amount and abs(amount) < 0.01:
        return f"${amount:.4f}"
    return f"${amount:,.2f}"


def _fmt_duration(ms: float | None) -> str:
    """Human duration from milliseconds: ``820ms`` / ``47.2s`` / ``2m 3s`` (sign-aware)."""
    amount = float(ms or 0.0)
    sign = "-" if amount < 0 else ""
    mag = abs(amount)
    if mag < 1:
        return "0ms"
    if mag < 1000:
        return f"{sign}{mag:.0f}ms"
    seconds = mag / 1000.0
    if seconds < 60:
        return f"{sign}{seconds:.1f}s"
    minutes, rem = divmod(int(round(seconds)), 60)
    return f"{sign}{minutes}m {rem}s"


def _fmt_signed_duration(ms: float | None) -> str:
    """A signed delta: ``+47.2s`` / ``-0.3s`` / ``~0ms`` for sub-millisecond noise."""
    amount = float(ms or 0.0)
    if abs(amount) < 1:
        return "~0ms"
    return ("+" if amount > 0 else "") + _fmt_duration(amount)


def _breakdown_str(breakdown: dict[str, int]) -> str:
    """Render a {label: count} breakdown as ``recorded_baseline×9, estimated_baseline×3``."""
    if not breakdown:
        return "none"
    return ", ".join(f"{label}×{count}" for label, count in sorted(breakdown.items(), key=lambda kv: (-kv[1], kv[0])))


def savings_statusline(totals: dict[str, Any]) -> str:
    """One-line, always-visible summary for a harness statusline."""
    serves = int(totals.get("routine_serves", 0))
    shadow = int(totals.get("shadow_serves", 0))
    advisory = int(totals.get("advisory_serves", 0))
    if serves == 0 and shadow == 0 and advisory == 0:
        return "etch ⚡ no serves yet, capturing & learning"
    if serves == 0 and advisory:
        return f"etch ⚡ advising · {advisory} matches · {_fmt_usd(totals.get('potential_cost_usd'))} potential if enforced"
    if serves == 0:
        return f"etch ⚡ learning · {shadow} shadow A/B · {_fmt_signed_duration(totals.get('shadow_wall_ms_saved'))} potential"
    return f"etch ⚡ {_fmt_usd(totals.get('cost_saved_usd'))} saved · {_fmt_duration(totals.get('wall_ms_saved'))} · {serves}× routine"


def savings_notification(totals: dict[str, Any]) -> str:
    """Short OS-notification message body."""
    serves = int(totals.get("routine_serves", 0))
    if serves == 0:
        shadow = int(totals.get("shadow_serves", 0))
        return f"Etchplan: learning from {shadow} shadow comparison(s); no routine serves yet."
    return f"Etchplan saved {_fmt_usd(totals.get('cost_saved_usd'))} and {_fmt_duration(totals.get('wall_ms_saved'))} across {serves} routine serve(s)."


def savings_terminal_report(totals: dict[str, Any]) -> str:
    """A boxed terminal panel. Left-bordered only, so emoji width never misaligns it."""
    scope = totals.get("scope", "all")
    serves = int(totals.get("routine_serves", 0))
    shadow = int(totals.get("shadow_serves", 0))
    advisory = int(totals.get("advisory_serves", 0))
    prov = totals.get("provenance_breakdown", {}) or {}
    title = f"Etchplan, savings ({'all plans' if scope == 'all' else scope})"
    lines = [f"┌─ {title} " + "─" * max(4, 56 - len(title))]
    if serves == 0 and shadow == 0 and advisory == 0:
        lines.append("│ No serves recorded yet.")
        lines.append("│ Capture sessions, compile a routine, and serve it, savings land here.")
        lines.append("└" + "─" * 60)
        return "\n".join(lines)
    lines.append(f"│ Routine serves: {serves}    Shadow A/B comparisons: {shadow}")
    lines.append(f"│ 💰 Money saved:  {_fmt_usd(totals.get('cost_saved_usd'))}   realized over {serves} serve(s)")
    time_line = f"│ ⏱  Time saved:   {_fmt_duration(totals.get('wall_ms_saved'))}   realized"
    if shadow:
        time_line += f"  ·  {_fmt_signed_duration(totals.get('shadow_wall_ms_saved'))} shadow-measured (potential)"
    lines.append(time_line)
    top = (totals.get("by_plan") or [])[:3]
    for entry in top:
        lines.append(f"│ ▸ {entry['plan_id']}: {_fmt_usd(entry['cost_saved_usd'])} over {entry['routine_serves']} serve(s)")
    if advisory:
        lines.append(f"│ ▷ Advisory matches: {advisory} (potential {_fmt_usd(totals.get('potential_cost_usd'))} if enforced)")
    lines.append(f"│ Money basis: {_breakdown_str(prov)}")
    lines.append("│ ⚠ exact only under its basis, on a subscription you save quota/messages, not $")
    lines.append("└" + "─" * 60)
    return "\n".join(lines)


def savings_html_report(totals: dict[str, Any]) -> str:
    """A self-contained (no external assets) HTML 'report screen' the CLI can open in a browser."""
    serves = int(totals.get("routine_serves", 0))
    rows = "".join(
        f"<tr><td>{_html.escape(str(entry['plan_id']))}</td><td>{_fmt_usd(entry['cost_saved_usd'])}</td>"
        f"<td>{_fmt_duration(entry['wall_ms_saved'])}</td><td>{entry['routine_serves']}</td></tr>"
        for entry in (totals.get("by_plan") or [])
    ) or "<tr><td colspan='4'>No realized routine serves yet.</td></tr>"
    prov = _html.escape(_breakdown_str(totals.get("provenance_breakdown", {}) or {}))
    return f"""<!doctype html>
<meta charset="utf-8"><title>Etchplan savings</title>
<style>
 body{{font:15px -apple-system,system-ui,sans-serif;max-width:760px;margin:40px auto;padding:0 16px;color:#1a1a1a}}
 .big{{display:flex;gap:24px;margin:24px 0}}
 .card{{flex:1;background:#f6f8fa;border:1px solid #e1e4e8;border-radius:10px;padding:16px}}
 .num{{font-size:30px;font-weight:700}} .lbl{{color:#666;font-size:13px}}
 table{{width:100%;border-collapse:collapse;margin-top:8px}} th,td{{text-align:left;padding:8px;border-bottom:1px solid #eee}}
 .note{{color:#8a6d00;background:#fff8e1;border:1px solid #ffe08a;border-radius:8px;padding:10px 12px;font-size:13px}}
</style>
<h1>⚡ Etchplan savings</h1>
<div class="big">
 <div class="card"><div class="num">{_fmt_usd(totals.get('cost_saved_usd'))}</div><div class="lbl">money saved · {serves} routine serve(s)</div></div>
 <div class="card"><div class="num">{_fmt_duration(totals.get('wall_ms_saved'))}</div><div class="lbl">time saved (realized)</div></div>
 <div class="card"><div class="num">{_fmt_signed_duration(totals.get('shadow_wall_ms_saved'))}</div><div class="lbl">{int(totals.get('shadow_serves', 0))} shadow A/B (potential)</div></div>
</div>
<table><thead><tr><th>Routine</th><th>Money saved</th><th>Time saved</th><th>Serves</th></tr></thead><tbody>{rows}</tbody></table>
<p class="note">Money basis: {prov}. Figures are exact only under their declared basis, on a subscription you save quota/messages, not invoice dollars.</p>
"""


def render_savings_report(totals: dict[str, Any], fmt: str = "terminal") -> str:
    """Render a savings-totals dict in the requested format (see ``REPORT_FORMATS``)."""
    if fmt == "json":
        return json.dumps(totals, indent=2, sort_keys=True)
    if fmt == "statusline":
        return savings_statusline(totals)
    if fmt == "notify":
        return savings_notification(totals)
    if fmt == "html":
        return savings_html_report(totals)
    if fmt == "terminal":
        return savings_terminal_report(totals)
    raise ValueError(f"unknown report format {fmt!r}; expected one of {REPORT_FORMATS}")


def compile_safety_report(patterns: list[Pattern], traces: list[Trace], min_compile_support: int = 5) -> dict[str, object]:
    """Assess whether mined benchmark patterns are ready for domain-specific compilation."""
    if not patterns:
        blockers = [
            compile_blocker(
                "insufficient_support",
                "no repeated workflow met the mining support threshold",
                {"support": 0, "support_threshold": min_compile_support},
            )
        ]
        return {
            "status": "not_safe_to_compile",
            "workflow_hint": None,
            "support": 0,
            "blockers": blockers,
            "reasons": blocker_messages(blockers),
        }
    pattern = patterns[0]
    blockers = compile_safety_blockers(pattern, traces, min_compile_support=min_compile_support)
    reasons = blocker_messages(blockers)
    return {
        "status": "candidate_compile_ready" if not reasons else "not_safe_to_compile",
        "workflow_hint": pattern.workflow_hint,
        "pattern_id": pattern.pattern_id,
        "support": pattern.support,
        "success_rate": pattern.success_rate,
        "mutating_steps": pattern.mutating_steps,
        "blockers": blockers,
        "reasons": reasons,
    }


def compile_safety_reasons(pattern: Pattern, traces: list[Trace], min_compile_support: int = 5) -> list[str]:
    """Return concrete reasons a mined benchmark pattern should stay in report-only mode."""
    return blocker_messages(compile_safety_blockers(pattern, traces, min_compile_support=min_compile_support))


def compile_safety_blockers(pattern: Pattern, traces: list[Trace], min_compile_support: int = 5) -> list[dict[str, object]]:
    """Return labeled blockers for the legacy generic compile-safety helper."""
    blockers: list[dict[str, object]] = []
    if pattern.support < min_compile_support:
        blockers.append(
            compile_blocker(
                "insufficient_support",
                f"support {pattern.support} is below compile threshold {min_compile_support}",
                {"support": pattern.support, "support_threshold": min_compile_support},
            )
        )
    if pattern.success_rate < 0.95:
        blockers.append(
            compile_blocker(
                "benchmark_oracle_ambiguous",
                f"success rate {pattern.success_rate:.3f} is below 0.950",
                {"success_rate": pattern.success_rate},
            )
        )
    if not pattern.workflow_hint.startswith("support_refund"):
        blockers.append(
            compile_blocker(
                "out_of_bounds_risk",
                f"no domain-specific compiler exists for workflow {pattern.workflow_hint!r}",
                {"workflow_hint": pattern.workflow_hint},
            )
        )
    if has_high_risk_mutation(traces):
        blockers.append(
            compile_blocker(
                "out_of_bounds_risk",
                "sample includes external or irreversible side-effect mutations that need benchmark-native dry-run replay",
                {"high_risk_mutation": True},
            )
        )
    unkeyed = [step.name for step in pattern.steps if step.is_mutating and step.mode != "dry_run" and not step.idempotency_supported]
    if unkeyed:
        blockers.append(
            compile_blocker(
                "mutating_without_idempotency",
                f"pattern includes live mutating steps without idempotency support: {sorted(set(unkeyed))}",
                {"steps": sorted(set(unkeyed))},
            )
        )
    return blockers


def has_high_risk_mutation(traces: list[Trace]) -> bool:
    """Detect high-risk benchmark mutations that need stronger replay before compilation."""
    high_risk = {Mutability.EXTERNAL_SIDE_EFFECT, Mutability.IRREVERSIBLE_OR_HIGH_RISK}
    return any(event.tool is not None and event.tool.mutability in high_risk for trace in traces for event in trace.events)
