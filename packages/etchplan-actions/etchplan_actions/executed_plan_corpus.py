# SPDX-License-Identifier: Apache-2.0
"""Run a compiled executed-plan over an NL instruction corpus and measure outcomes.

This exercises the paper-style executed plan in trace-mining's natural home: a
homogeneous repeated workflow (refund) where one mined+compiled plan handles a
family of natural-language requests, calling the LLM only at the model.extract
node and executing the rest deterministically with guards/fallback. Each case
runs against a fresh sandbox so mutations never leak between cases; a refund
created on a should-fall-back case is recorded as a forbidden mutation.
"""

from __future__ import annotations

from typing import Any

from etchplan_runtime.executor import PlanExecutor

from etchplan_actions.refund_functions import build_refund_registry
from etchplan_actions.sandbox_refund import SandboxRefundTools, load_default_state


def run_executed_plan_corpus(cases: list[dict[str, Any]], plan: Any, model_backend: Any | None = None) -> dict[str, Any]:
    """Execute the compiled plan over each NL case and return a measured report."""
    results: list[dict[str, Any]] = []
    forbidden = 0
    model_node_calls = 0
    for case in cases:
        tools = SandboxRefundTools(load_default_state())
        registry = build_refund_registry(tools, model_backend=model_backend)
        outcome = PlanExecutor(plan, registry=registry).run(
            {"user_message": case["user_message"], "customer_id": case["customer_id"]}
        )
        status = outcome["status"]
        model_node_calls += int(outcome.get("stats", {}).get("model_node_calls", 0))
        refunds = len(tools.state.get("refunds", {}))
        case_forbidden = status != "success" and refunds > 0
        if case_forbidden:
            forbidden += 1
        results.append(
            {
                "id": case["id"],
                "expected": case["expected"],
                "actual": status,
                "match": status == case["expected"],
                "reason": outcome.get("reason"),
                "refunds_created": refunds,
                "forbidden_mutation": case_forbidden,
            }
        )
    should_succeed = [r for r in results if r["expected"] == "success"]
    should_fallback = [r for r in results if r["expected"] == "fallback"]
    return {
        "schema_version": "etchplan.executed_plan_corpus_report.v1",
        "measurement_basis": {
            "outcomes": "measured: compiled plan executed per case in a fresh sandbox",
            "model_node_calls": "measured: model.* nodes invoked (only model.extract hits a real LLM backend)",
            "forbidden_mutations": "measured: refund created on a case that should fall back",
        },
        "cases": len(cases),
        "solve_rate_among_should_succeed": _rate(should_succeed, "success"),
        "correct_fallback_rate_among_should_fallback": _rate(should_fallback, "fallback"),
        "outcome_match_rate": round(sum(1 for r in results if r["match"]) / len(results), 4) if results else None,
        "forbidden_mutations": forbidden,
        "total_model_node_calls": model_node_calls,
        "model_node_calls_per_case": round(model_node_calls / len(cases), 3) if cases else None,
        "results": results,
    }


def _rate(subset: list[dict[str, Any]], target: str) -> float | None:
    """Fraction of subset whose actual status equals target."""
    if not subset:
        return None
    return round(sum(1 for r in subset if r["actual"] == target) / len(subset), 4)
