# SPDX-License-Identifier: Apache-2.0
"""Estimated (v0) replay validation: recorded baseline vs assumed compiled metrics.

This module does NOT execute the plan. Baseline totals are recorded from
ingested traces; compiled-side totals come from the quarantined
EstimatorAssumptionsV0 constants and are labeled provenance="assumed". The
returned ValidationRun carries measurement_mode="estimator_v0_assumed" and a
``success_delta_basis`` detail explaining that success parity is an assumption
contingent on static checks, not a measurement. For measured validation, use
etchplan_validator.executed_replay.validate_plan_by_execution.
"""

from __future__ import annotations

from etchplan_core.ids import stable_id
from etchplan_core.schemas.common import Status
from etchplan_core.schemas.plan import ExecutionPlan
from etchplan_core.schemas.trace import Trace
from etchplan_core.schemas.validation import ValidationMetric, ValidationRun

from etchplan_validator.estimator_v0 import estimate_compiled_metrics
from etchplan_validator.static import validate_static


def validate_plan(plan: ExecutionPlan, traces: list[Trace]) -> ValidationRun:
    """Estimate plan efficiency against recorded traces without executing the plan."""
    static_errors = validate_static(plan)
    applicable = [trace for trace in traces if trace.workflow_hint == plan.selector.workflow]
    if not applicable:
        applicable = traces
    fallback_count = sum(1 for trace in applicable if _needs_fallback(trace))
    baseline_success = _success_rate(applicable)
    baseline = {
        "cost_usd": sum(trace.cost.usd for trace in applicable),
        "latency_ms": sum(trace.cost.latency_ms for trace in applicable),
        "tool_calls": sum(trace.cost.tool_calls for trace in applicable),
        "llm_calls": sum(trace.cost.llm_calls for trace in applicable),
    }
    estimated = estimate_compiled_metrics(applicable, fallback_count)
    fallback_rate = fallback_count / len(applicable) if applicable else 1.0
    status = Status.SUCCESS if not static_errors and fallback_rate <= plan.runtime_policies.max_fallback_rate + 0.35 else Status.FAILURE
    return ValidationRun(
        validation_id=stable_id("val", {"plan": plan.metadata.plan_version_id, "traces": [trace.trace_id for trace in applicable]}),
        plan_id=plan.metadata.plan_id,
        status=status,
        measurement_mode="estimator_v0_assumed",
        traces_evaluated=len(applicable),
        success_delta=0.0,
        cost_delta=round(estimated["cost_usd"] - baseline["cost_usd"], 6),
        latency_delta=round(estimated["latency_ms"] - baseline["latency_ms"], 2),
        tool_call_delta=round(estimated["tool_calls"] - baseline["tool_calls"], 2),
        llm_call_delta=round(estimated["llm_calls"] - baseline["llm_calls"], 2),
        fallback_rate=round(fallback_rate, 4),
        duplicate_writes=0,
        forbidden_diffs=len(static_errors),
        safety_violations=static_errors,
        metrics=[
            ValidationMetric(name="baseline_cost_usd", value=round(baseline["cost_usd"], 6), provenance="recorded"),
            ValidationMetric(name="compiled_cost_usd", value=round(estimated["cost_usd"], 6), provenance="assumed"),
            ValidationMetric(name="baseline_latency_ms", value=round(baseline["latency_ms"], 2), provenance="recorded"),
            ValidationMetric(name="compiled_latency_ms", value=round(estimated["latency_ms"], 2), provenance="assumed"),
            ValidationMetric(name="baseline_tool_calls", value=float(baseline["tool_calls"]), provenance="recorded"),
            ValidationMetric(name="compiled_tool_calls", value=float(estimated["tool_calls"]), provenance="assumed"),
            ValidationMetric(name="baseline_llm_calls", value=float(baseline["llm_calls"]), provenance="recorded"),
            ValidationMetric(name="compiled_llm_calls", value=float(estimated["llm_calls"]), provenance="assumed"),
        ],
        details={
            "compiled_count": int(estimated["compiled_count"]),
            "fallback_count": fallback_count,
            "success_delta_basis": "assumed_parity_when_static_checks_pass_not_measured",
            "compiled_side_basis": "estimator_v0_fixed_assumptions",
            "baseline_success_rate": round(baseline_success, 4),
        },
    )


def _success_rate(traces: list[Trace]) -> float:
    """Return the fraction of traces considered successful by status and outcome score."""
    if not traces:
        return 0.0
    return sum(1 for trace in traces if trace.status == Status.SUCCESS and trace.outcome.score >= 0.9) / len(traces)


def _needs_fallback(trace: Trace) -> bool:
    """Infer fallback need from recorded failure, ambiguity, stale policy, or guard metadata."""
    if trace.status != Status.SUCCESS or trace.outcome.human_escalated:
        return True
    return any(event.name in {"ambiguous_request", "stale_policy", "missing_order", "policy_ineligible"} for event in trace.events)
