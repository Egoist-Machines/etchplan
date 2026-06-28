# SPDX-License-Identifier: Apache-2.0
"""Candidate plan generation and measured-replay ranking.

Synthesis emits a small set of plan variants instead of exactly one; each is
validated by executed replay and the ranking prefers safety first, outcome
agreement second, and measured efficiency last. Cost signals are used only to
RANK candidates (mirroring the cost-model discipline in arXiv:2605.21470), the winner's reported numbers come from its own measured validation run.
"""

from __future__ import annotations

import json
import re

from etchplan_core.ids import stable_id
from etchplan_core.schemas.pattern import Pattern
from etchplan_core.schemas.plan import ExecutionPlan, PlanNode
from etchplan_core.schemas.trace import Trace
from etchplan_core.schemas.validation import ValidationRun

from etchplan_compiler.planner import compile_pattern

VAR_REF_RE = re.compile(r"vars\.([A-Za-z_][\w]*)")


def synthesize_candidate_plans(pattern: Pattern) -> list[ExecutionPlan]:
    """Return the canonical synthesized plan plus safe leaner variants."""
    canonical = compile_pattern(pattern)
    candidates = [canonical]
    lean = eliminate_dead_reads(canonical)
    if lean is not None:
        candidates.append(lean)
    return candidates


def eliminate_dead_reads(plan: ExecutionPlan) -> ExecutionPlan | None:
    """Drop read-only tool nodes whose outputs nothing consumes; None if no change.

    A node is removable only when it is a read-only tool call with no guards
    and its output variable is never referenced by any other node's args,
    guards, gate predicates, plan outputs, or fallbacks.
    """
    referenced = _referenced_vars(plan)
    removable = [
        node.id
        for node in plan.nodes
        if node.type == "tool.call"
        and (node.mutability or "read_only") == "read_only"
        and not node.guards
        and node.output.get("var")
        and node.output["var"] not in referenced
    ]
    if not removable:
        return None
    nodes = [node for node in plan.nodes if node.id not in removable]
    return plan.model_copy(
        update={
            "nodes": nodes,
            "metadata": plan.metadata.model_copy(
                update={
                    "name": f"{plan.metadata.name}_lean",
                    "plan_version_id": stable_id("planver", {"base": plan.metadata.plan_version_id, "removed": sorted(removable)}),
                    "description": f"{plan.metadata.description} Lean variant without unconsumed reads: {sorted(removable)}.",
                }
            ),
        },
        deep=True,
    )


def _referenced_vars(plan: ExecutionPlan) -> set[str]:
    """Collect every output variable referenced anywhere outside its own node."""
    referenced: set[str] = set()
    for node in plan.nodes:
        own = node.output.get("var")
        payload = json.dumps({"args": node.args, "guards": node.guards, "input": node.input}, sort_keys=True)
        for var in VAR_REF_RE.findall(payload):
            if var != own:
                referenced.add(var)
    tail = json.dumps({"outputs": plan.outputs, "fallbacks": plan.fallbacks}, sort_keys=True)
    referenced.update(VAR_REF_RE.findall(tail))
    return referenced


def rank_candidates_by_replay(
    candidates: list[ExecutionPlan],
    traces: list[Trace],
    harness: object,
) -> list[tuple[ExecutionPlan, ValidationRun]]:
    """Validate every candidate by executed replay and rank safest-then-cheapest.

    Order: zero safety violations and zero divergent successes first, then
    higher measured success agreement, then fewer measured compiled tool
    calls, then lower measured compiled cost.
    """
    from etchplan_validator.executed_replay import validate_plan_by_execution

    ranked = [(plan, validate_plan_by_execution(plan, traces, harness)) for plan in candidates]

    def sort_key(item: tuple[ExecutionPlan, ValidationRun]) -> tuple:
        plan, run = item
        metrics = {metric.name: metric.value for metric in run.metrics}
        return (
            len(run.safety_violations),
            metrics.get("divergent_success_count", 0.0),
            -run.success_delta,
            run.fallback_rate,
            metrics.get("compiled_tool_calls", float("inf")),
            metrics.get("compiled_cost_usd", float("inf")),
            len(plan.nodes),
        )

    return sorted(ranked, key=sort_key)


def _node_summary(node: PlanNode) -> str:
    """Short label for ranking summaries."""
    return f"{node.id}({node.type})"


def ranking_summary(ranked: list[tuple[ExecutionPlan, ValidationRun]]) -> list[dict[str, object]]:
    """Compact, JSON-safe view of a candidate ranking for CLI output."""
    rows = []
    for plan, run in ranked:
        metrics = {metric.name: metric.value for metric in run.metrics}
        rows.append(
            {
                "plan_version_id": plan.metadata.plan_version_id,
                "name": plan.metadata.name,
                "nodes": len(plan.nodes),
                "measurement_mode": run.measurement_mode,
                "safety_violations": len(run.safety_violations),
                "success_delta": run.success_delta,
                "fallback_rate": run.fallback_rate,
                "compiled_tool_calls_measured": metrics.get("compiled_tool_calls"),
                "compiled_cost_usd_measured": metrics.get("compiled_cost_usd"),
            }
        )
    return rows
