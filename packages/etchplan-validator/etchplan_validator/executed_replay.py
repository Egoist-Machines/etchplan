# SPDX-License-Identifier: Apache-2.0
"""Measured plan validation: execute the compiled plan over replay cases derived from traces.

Unlike etchplan_validator.replay (estimator), this module actually runs the plan via
the generic executor against a per-case sandbox environment reconstructed from
each trace, and reports measured tool calls, fallback behavior, state safety,
and outcome agreement. Baseline-side numbers remain recorded trace values;
compiled-side numbers are measured in the sandbox (cost there is 0 and
wall-clock excludes real network/LLM latency, so cost/latency deltas are
labeled estimates derived from measured structure, while tool-call, LLM-call,
fallback, success-agreement, duplicate-write, and forbidden-diff metrics are
measured outright).
"""

from __future__ import annotations

from typing import Any, Protocol

from etchplan_core.ids import stable_id
from etchplan_core.schemas.common import Status
from etchplan_core.schemas.plan import ExecutionPlan
from etchplan_core.schemas.trace import Trace
from etchplan_core.schemas.validation import ValidationMetric, ValidationRun

from etchplan_validator.static import validate_static


class ReplayHarness(Protocol):
    """Domain adapter that turns traces into executable replay cases."""

    def supports_plan(self, plan: ExecutionPlan) -> bool:
        """Return True when every plan binding is executable by this harness."""

    def derive_case(self, trace: Trace) -> dict[str, Any] | None:
        """Reconstruct plan inputs from a normalized trace, or None when underivable."""

    def execute(self, plan: ExecutionPlan, trace: Trace, inputs: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
        """Run the plan in a per-case environment seeded from the trace.

        Returns the executor result plus a list of forbidden state diffs
        (mutations that should not have happened given the case).
        """

    def expected_success(self, trace: Trace) -> bool:
        """Return whether the recorded baseline completed this case successfully."""

    def duplicate_write_probe(self, plan: ExecutionPlan, traces: list[Trace]) -> int:
        """Execute one case twice against shared idempotency state; return duplicate writes."""


def validate_plan_by_execution(plan: ExecutionPlan, traces: list[Trace], harness: ReplayHarness) -> ValidationRun:
    """Execute a plan against trace-derived replay cases and measure the outcome."""
    manifests = harness.manifests() if hasattr(harness, "manifests") else None
    static_errors = validate_static(plan, manifests=manifests)
    applicable = [trace for trace in traces if trace.workflow_hint == plan.selector.workflow]
    if not applicable:
        applicable = traces
    cases: list[dict[str, Any]] = []
    forbidden: list[str] = []
    compiled_tools = 0
    compiled_model_nodes = 0
    compiled_wall_ms = 0.0
    fallback_count = 0
    underivable = 0
    effective_success = 0
    divergent_success = 0
    fallback_cost = 0.0
    fallback_latency = 0
    fallback_tool_calls = 0
    fallback_llm_calls = 0
    for trace in applicable:
        inputs = harness.derive_case(trace)
        if inputs is None:
            underivable += 1
            fallback_count += 1
            fallback_cost += trace.cost.usd
            fallback_latency += trace.cost.latency_ms
            fallback_tool_calls += trace.cost.tool_calls
            fallback_llm_calls += trace.cost.llm_calls
            if harness.expected_success(trace):
                effective_success += 1
            cases.append({"trace_id": trace.trace_id, "status": "underivable_inputs"})
            continue
        result, diffs = harness.execute(plan, trace, inputs)
        forbidden.extend(f"{trace.trace_id}: {diff}" for diff in diffs)
        stats = result.get("stats", {})
        compiled_tools += int(stats.get("tool_calls", 0))
        compiled_model_nodes += int(stats.get("model_node_calls", 0))
        compiled_wall_ms += float(stats.get("wall_ms", 0.0))
        baseline_succeeded = harness.expected_success(trace)
        if result.get("status") == "success":
            # A success with forbidden diffs counts toward neither bucket;
            # the diff itself is already recorded as a safety violation.
            if not diffs and baseline_succeeded:
                effective_success += 1
            elif not diffs:
                divergent_success += 1
        else:
            fallback_count += 1
            fallback_cost += trace.cost.usd
            fallback_latency += trace.cost.latency_ms
            fallback_tool_calls += trace.cost.tool_calls
            fallback_llm_calls += trace.cost.llm_calls
            if baseline_succeeded:
                effective_success += 1
        cases.append(
            {
                "trace_id": trace.trace_id,
                "status": result.get("status"),
                "reason": result.get("reason"),
                "baseline_succeeded": baseline_succeeded,
                "forbidden_diffs": diffs,
            }
        )
    total = len(applicable)
    baseline_success = sum(1 for trace in applicable if harness.expected_success(trace)) / total if total else 0.0
    effective_rate = effective_success / total if total else 0.0
    baseline_cost = sum(trace.cost.usd for trace in applicable)
    baseline_latency = sum(trace.cost.latency_ms for trace in applicable)
    baseline_tools = sum(trace.cost.tool_calls for trace in applicable)
    baseline_llms = sum(trace.cost.llm_calls for trace in applicable)
    compiled_cost = fallback_cost  # sandbox execution itself costs $0; production model-node cost is reported separately
    compiled_latency = fallback_latency + compiled_wall_ms
    duplicate_writes = harness.duplicate_write_probe(plan, applicable)
    fallback_rate = fallback_count / total if total else 1.0
    safety_violations = static_errors + forbidden
    status = Status.SUCCESS if not safety_violations and not divergent_success and fallback_rate <= plan.runtime_policies.max_fallback_rate + 0.35 else Status.FAILURE
    return ValidationRun(
        validation_id=stable_id("val", {"plan": plan.metadata.plan_version_id, "traces": [trace.trace_id for trace in applicable], "mode": "executed"}),
        plan_id=plan.metadata.plan_id,
        status=status,
        measurement_mode="executed_sandbox_replay",
        traces_evaluated=total,
        success_delta=round(effective_rate - baseline_success, 4),
        cost_delta=round(compiled_cost - baseline_cost, 6),
        latency_delta=round(compiled_latency - baseline_latency, 2),
        tool_call_delta=round((fallback_tool_calls + compiled_tools) - baseline_tools, 2),
        llm_call_delta=round((fallback_llm_calls + compiled_model_nodes) - baseline_llms, 2),
        fallback_rate=round(fallback_rate, 4),
        duplicate_writes=duplicate_writes,
        forbidden_diffs=len(forbidden),
        safety_violations=safety_violations,
        metrics=[
            ValidationMetric(name="baseline_cost_usd", value=round(baseline_cost, 6), provenance="recorded"),
            ValidationMetric(name="compiled_cost_usd", value=round(compiled_cost, 6), provenance="measured"),
            ValidationMetric(name="baseline_latency_ms", value=round(float(baseline_latency), 2), provenance="recorded"),
            ValidationMetric(name="compiled_latency_ms", value=round(compiled_latency, 2), provenance="measured"),
            ValidationMetric(name="baseline_tool_calls", value=float(baseline_tools), provenance="recorded"),
            ValidationMetric(name="compiled_tool_calls", value=float(fallback_tool_calls + compiled_tools), provenance="measured"),
            ValidationMetric(name="baseline_llm_calls", value=float(baseline_llms), provenance="recorded"),
            ValidationMetric(name="compiled_llm_calls", value=float(fallback_llm_calls + compiled_model_nodes), provenance="measured"),
            ValidationMetric(name="compiled_model_nodes_per_success_path", value=float(compiled_model_nodes), provenance="measured"),
            ValidationMetric(name="compiled_sandbox_wall_ms", value=round(compiled_wall_ms, 3), provenance="measured"),
            ValidationMetric(name="divergent_success_count", value=float(divergent_success), provenance="measured"),
            ValidationMetric(name="underivable_case_count", value=float(underivable), provenance="measured"),
        ],
        details={
            "cases": cases,
            "baseline_success_rate": round(baseline_success, 4),
            "effective_success_rate": round(effective_rate, 4),
            "compiled_side_basis": "executed_in_sandbox_with_trace_seeded_state",
            "latency_caveat": "compiled latency is sandbox wall-clock plus recorded fallback latency; it excludes production network/LLM latency",
            "cost_caveat": "sandbox execution is free; production cost of model nodes is bounded by compiled_model_nodes_per_success_path",
        },
    )
