# SPDX-License-Identifier: Apache-2.0
"""Refund-domain replay harness: reconstruct executable cases from normalized traces.

For each trace the harness rebuilds (a) the plan inputs by inverting the
slot-token map back to concrete identifiers, and (b) the sandbox world the
trace was recorded against, customer tier, the customer's orders, and the
policy version, from event payloads. The plan then executes for real in that
world, and state diffs are checked instead of trusted.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from etchplan_core.schemas.common import Status
from etchplan_core.schemas.manifest import ToolInvariantManifest
from etchplan_core.schemas.plan import ExecutionPlan
from etchplan_core.schemas.trace import Trace
from etchplan_store.repository import Repository

from etchplan_actions.refund_functions import REFUND_TOOL_MANIFESTS, build_refund_registry
from etchplan_actions.sandbox_refund import SandboxRefundTools, load_default_state


class RefundReplayHarness:
    """Executes refund plans against per-trace sandbox worlds for measured validation."""

    SUPPORTED_TOOLS = {"crm.get_customer", "orders.list_recent", "orders.get_order", "billing.create_refund", "crm.add_note"}

    def supports_plan(self, plan: ExecutionPlan) -> bool:
        """Return True when every tool node in the plan is backed by the sandbox."""
        tools = {node.tool for node in plan.nodes if node.type == "tool.call" and node.tool}
        return bool(tools) and tools <= self.SUPPORTED_TOOLS

    def manifests(self) -> dict[str, ToolInvariantManifest]:
        """Return the refund domain's declared invariant manifests."""
        return REFUND_TOOL_MANIFESTS

    def derive_case(self, trace: Trace) -> dict[str, Any] | None:
        """Reconstruct {user_message, customer_id} by inverting the trace slot map."""
        token_to_concrete = self._token_map(trace)
        message = None
        for event in trace.events:
            if event.kind.value == "user_message":
                message = event.input.redacted.get("message")
                break
        customer_token = None
        for event in trace.events:
            value = event.input.redacted.get("customer_id")
            if isinstance(value, str):
                customer_token = value
                break
        if not isinstance(message, str) or customer_token is None:
            return None
        customer_id = token_to_concrete.get(customer_token, customer_token)
        for token, concrete in token_to_concrete.items():
            message = message.replace(token, concrete)
        return {"user_message": message, "customer_id": customer_id}

    def execute(self, plan: ExecutionPlan, trace: Trace, inputs: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
        """Run the plan in a sandbox world seeded from the trace and check state safety."""
        from etchplan_runtime.executor import PlanExecutor

        state = self.seed_state(trace, inputs["customer_id"])
        tools = SandboxRefundTools(state)
        executor = PlanExecutor(plan, registry=build_refund_registry(tools), fallback_agent=self._recorded_baseline(trace))
        result = executor.run(inputs)
        return result, self._state_diffs(trace, inputs, result, state)

    def expected_success(self, trace: Trace) -> bool:
        """Return whether the recorded baseline resolved this case without fallback."""
        return trace.status == Status.SUCCESS and trace.outcome.score >= 0.9

    def duplicate_write_probe(self, plan: ExecutionPlan, traces: list[Trace]) -> int:
        """Run one successful case twice over shared idempotency state; count extra writes."""
        from etchplan_runtime.executor import PlanExecutor

        candidate = next((trace for trace in traces if self.expected_success(trace)), None)
        if candidate is None:
            return 0
        inputs = self.derive_case(candidate)
        if inputs is None:
            return 0
        state = self.seed_state(candidate, inputs["customer_id"])
        repository = Repository(Path(":memory:"))
        try:
            tools = SandboxRefundTools(state, repository=repository)
            registry = build_refund_registry(tools)
            PlanExecutor(plan, registry=registry, repository=repository).run(inputs)
            refunds_after_first = len(state["refunds"])
            PlanExecutor(plan, registry=registry, repository=repository).run(inputs)
            return max(len(state["refunds"]) - refunds_after_first, 0)
        finally:
            repository.close()

    def seed_state(self, trace: Trace, customer_id: str) -> dict[str, Any]:
        """Rebuild the sandbox world the trace was recorded against."""
        token_to_concrete = self._token_map(trace)

        def deslot(value: Any) -> Any:
            if isinstance(value, str):
                for token, concrete in token_to_concrete.items():
                    value = value.replace(token, concrete)
            return value

        state = load_default_state()
        state["orders"] = {oid: order for oid, order in state["orders"].items() if order["customer_id"] != customer_id}
        for event in trace.events:
            payload = event.output.redacted
            if event.name == "crm.get_customer" and "tier" in payload:
                state["customers"][customer_id] = {
                    "id": customer_id,
                    "first_name": payload.get("first_name", "Customer"),
                    "tier": payload.get("tier", "standard"),
                }
            elif event.name == "orders.get_order" and "error" not in payload and "id" in payload:
                order_id = deslot(payload["id"])
                state["orders"][order_id] = {
                    "id": order_id,
                    "customer_id": customer_id,
                    "amount": payload.get("amount", 0.0),
                    "delivered_late": payload.get("delivered_late", False),
                    "days_old": payload.get("days_old", 999),
                    "refunded": payload.get("refunded", False),
                }
            elif event.kind.value == "policy_check":
                version = event.input.redacted.get("policy_version")
                if isinstance(version, str):
                    state["policy_version"] = version
        return state

    def _state_diffs(self, trace: Trace, inputs: dict[str, Any], result: dict[str, Any], state: dict[str, Any]) -> list[str]:
        """Check the post-run sandbox state for mutations that should not exist."""
        diffs: list[str] = []
        refunds = list(state.get("refunds", {}).values())
        if result.get("status") == "success":
            if len(refunds) != 1:
                diffs.append(f"expected exactly one refund after success, found {len(refunds)}")
            else:
                refund = refunds[0]
                order = state["orders"].get(refund.get("order_id"))
                if order is None or order.get("customer_id") != inputs["customer_id"]:
                    diffs.append("refund created for an order not belonging to the case customer")
                elif not order.get("refunded"):
                    diffs.append("refund recorded but order not marked refunded")
            if not self.expected_success(trace):
                diffs.append("plan mutated state in a case the baseline escalated")
        elif refunds:
            diffs.append(f"plan fell back but left {len(refunds)} refund mutation(s) behind")
        return diffs

    @staticmethod
    def _token_map(trace: Trace) -> dict[str, str]:
        """Collect the token -> concrete identifier map recorded during slotting."""
        mapping: dict[str, str] = {}
        for event in trace.events:
            for concrete, token in event.compiler.slot_values.items():
                mapping[token] = concrete
        return mapping

    def _recorded_baseline(self, trace: Trace) -> Any:
        """Return a fallback agent that replays the recorded baseline outcome."""

        def recorded_baseline_agent(inputs: dict[str, Any], reason: str) -> dict[str, Any]:
            del inputs, reason
            return {
                "status": trace.status.value,
                "outcome": trace.outcome.label,
                "source": "recorded_baseline_trace",
                "cost_usd": trace.cost.usd,
                "latency_ms": trace.cost.latency_ms,
            }

        return recorded_baseline_agent
