# SPDX-License-Identifier: Apache-2.0
"""Hand-written reference plans kept as verification fixtures for the generic runtime.

These are NOT compiler output. The synthesized plan from etchplan_compiler.planner is
what the pipeline produces; this module preserves the original hand-authored
refund plan so tests can verify the generic interpreter executes an
independently written plan correctly.
"""

from __future__ import annotations

from datetime import UTC, datetime

from etchplan_core.ids import stable_id
from etchplan_core.schemas.plan import ExecutionPlan, PlanBudget, PlanMetadata, PlanNode, PlanSelector
from etchplan_core.schemas.policy import RuntimePolicy


def reference_refund_plan() -> ExecutionPlan:
    """Return the hand-written refund fast-path plan used as a runtime fixture."""
    return ExecutionPlan(
        apiVersion="etchplan/v1alpha1",
        kind="ExecutionPlan",
        metadata=PlanMetadata(
            plan_id="plan_refund_reference",
            plan_version_id=stable_id("planver", {"fixture": "reference_refund_plan"}),
            name="refund_fast_path_reference",
            description="Hand-written refund plan retained as a generic-runtime verification fixture.",
            source_patterns=[],
            created_at=datetime.now(UTC).isoformat(),
        ),
        selector=PlanSelector(
            workflow="support_refund",
            input_predicates=[{"field": "user_message.intent", "op": "in", "value": ["refund_request", "late_delivery_refund"]}],
            confidence_threshold=0.82,
        ),
        budget=PlanBudget(max_cost_usd=0.015, max_latency_ms=2000, max_tool_calls=5),
        inputs={
            "schema": {
                "type": "object",
                "required": ["user_message", "customer_id"],
                "properties": {"user_message": {"type": "string"}, "customer_id": {"type": "string"}},
            }
        },
        state_requirements={
            "required_resources": ["customer_profile", "recent_orders", "refund_policy"],
            "freshness": {"customer_profile": "5m", "recent_orders": "5m", "refund_policy": "24h"},
        },
        nodes=reference_refund_nodes(),
        outputs={
            "response": "{{ vars.final_response.text }}",
            "structured": {
                "refund_id": "{{ vars.refund.id }}",
                "order_id": "{{ vars.selected_order.id }}",
                "amount": "{{ vars.eligibility.amount }}",
            },
        },
        fallbacks={
            "fallback_original_agent": {
                "type": "agent.invoke",
                "agent": "support_agent_baseline",
                "reason": "{{ runtime.last_guard_failure }}",
            },
            "use_unpolished_template": {"type": "return", "value": "{{ vars.response_draft }}"},
        },
        runtime_policies=RuntimePolicy(),
    )


def reference_refund_nodes() -> list[PlanNode]:
    """Return the hand-written refund node sequence with guards before live mutations."""
    return [
        PlanNode(id="classify_request", type="model.classifier", args={"text": "{{ inputs.user_message }}"}, output={"var": "request_class"}, guards=[{"assert": "request_class.confidence >= 0.82", "reason": "low_intent_confidence", "on_fail": "fallback_original_agent"}]),
        PlanNode(id="get_customer", type="tool.call", tool="crm.get_customer", args={"customer_id": "{{ inputs.customer_id }}"}, output={"var": "customer"}),
        PlanNode(id="list_recent_orders", type="tool.call", tool="orders.list_recent", args={"customer_id": "{{ inputs.customer_id }}", "days": 30}, output={"var": "orders"}),
        PlanNode(id="select_order", type="deterministic.function", function="select_refundable_order", args={"user_message": "{{ inputs.user_message }}", "orders": "{{ vars.orders }}"}, output={"var": "selected_order"}, guards=[{"assert": "selected_order != null", "reason": "no_refundable_order", "on_fail": "fallback_original_agent"}]),
        PlanNode(id="check_policy", type="deterministic.function", function="refund_policy_check", args={"order": "{{ vars.selected_order }}", "customer": "{{ vars.customer }}", "policy_version": "refund_policy_2026_04"}, output={"var": "eligibility"}, guards=[{"assert": "eligibility.allowed == true", "reason_from": "eligibility.reason", "on_fail": "fallback_original_agent"}]),
        PlanNode(id="dry_run_refund", type="tool.call", tool="billing.create_refund", mode="dry_run", args={"order_id": "{{ vars.selected_order.id }}", "amount": "{{ vars.eligibility.amount }}", "reason": "{{ vars.eligibility.reason }}", "idempotency_key": "refund:{{ vars.selected_order.id }}"}, output={"var": "refund_preview"}, guards=[{"assert": "refund_preview.valid == true", "reason_from": "refund_preview.reason", "on_fail": "fallback_original_agent"}]),
        PlanNode(id="mutation_gate", type="policy.check", policy="refund_mutation_policy_v1", input={"customer": "{{ vars.customer }}", "order": "{{ vars.selected_order }}", "eligibility": "{{ vars.eligibility }}", "refund_preview": "{{ vars.refund_preview }}"}, on_fail="fallback_original_agent"),
        PlanNode(id="create_refund", type="tool.call", tool="billing.create_refund", mode="live", args={"order_id": "{{ vars.selected_order.id }}", "amount": "{{ vars.eligibility.amount }}", "reason": "{{ vars.eligibility.reason }}", "idempotency_key": "refund:{{ vars.selected_order.id }}"}, output={"var": "refund"}),
        PlanNode(id="draft_response", type="template.render", template="refund_success_v2", args={"first_name": "{{ vars.customer.first_name }}", "amount": "{{ vars.eligibility.amount }}", "refund_id": "{{ vars.refund.id }}"}, output={"var": "response_draft"}),
        PlanNode(id="polish_response", type="model.generate", args={"draft": "{{ vars.response_draft }}", "user_message": "{{ inputs.user_message }}"}, output={"var": "final_response"}, guards=[{"assert": "final_response.contains_refund_id == true", "reason": "missing_refund_id_in_polished_response", "on_fail": "use_unpolished_template"}]),
        PlanNode(id="update_crm_note", type="tool.call", tool="crm.add_note", args={"customer_id": "{{ inputs.customer_id }}", "note": "Refund {{ vars.refund.id }} created for order {{ vars.selected_order.id }}.", "idempotency_key": "crmnote:refund:{{ vars.refund.id }}"}, output={"var": "crm_note"}),
    ]
