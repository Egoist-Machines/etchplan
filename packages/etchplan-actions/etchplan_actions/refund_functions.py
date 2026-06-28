# SPDX-License-Identifier: Apache-2.0
"""Refund-domain registry bindings for the generic plan executor.

All refund-specific behavior lives here, keyed by the action names observed in
traces (and the legacy fixture node names), so etchplan-runtime stays domain-free.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from etchplan_core.schemas.manifest import ToolInvariantManifest
from etchplan_ingest.slotter import SLOT_PATTERNS
from etchplan_runtime.registry import PolicyViolation, Registry

from etchplan_actions.sandbox_refund import SandboxRefundTools

if TYPE_CHECKING:  # avoid a runtime import cycle; annotations are strings under `from __future__`
    from etchplan_compiler.per_task_jit import ToolCatalog

REFUND_ID_RE = re.compile(r"\brf_[A-Za-z0-9_-]+\b")
REQUIRED_POLICY_VERSION = "refund_policy_2026_04"

# Author-declared invariant contracts for the refund domain. The mutation gate
# is a policy.check node, so its node id ("mutation_gate") becomes a fact that
# the live refund call requires.
REFUND_TOOL_MANIFESTS: dict[str, ToolInvariantManifest] = {
    manifest.name: manifest
    for manifest in [
        ToolInvariantManifest(name="crm.get_customer", postconditions=["customer_loaded"]),
        ToolInvariantManifest(name="orders.list_recent", preconditions=["customer_loaded"], postconditions=["orders_listed"]),
        ToolInvariantManifest(name="orders.get_order", postconditions=["order_loaded"]),
        ToolInvariantManifest(name="select_refundable_order", preconditions=["orders_listed"], postconditions=["order_loaded"]),
        ToolInvariantManifest(name="refund_policy_check", preconditions=["order_loaded"], postconditions=["eligibility_checked"]),
        ToolInvariantManifest(name="billing.create_refund[dry_run]", preconditions=["order_loaded", "eligibility_checked"], postconditions=["refund_previewed"]),
        ToolInvariantManifest(name="billing.create_refund[live]", preconditions=["refund_previewed", "mutation_gate"], postconditions=["refund_created"]),
        ToolInvariantManifest(name="crm.add_note", preconditions=["refund_created"]),
    ]
}


def classify_refund_request(text: str | None = None, prompt: str | None = None) -> dict[str, Any]:
    """Deterministic stand-in for the intent classifier (LLM in production)."""
    message = (text or prompt or "").lower()
    if "refund" in message and "maybe" not in message and "not sure" not in message:
        return {"intent": "refund_request", "confidence": 0.93}
    return {"intent": "unknown", "confidence": 0.4}


def extract_slots(text: str, **_: Any) -> dict[str, str | None]:
    """Extract identifier slots from free text using the ingestion slot patterns.

    Accepts and ignores extra kwargs (e.g. ``schema``) so it can serve as the
    deterministic fallback for a ``model.extract`` node when no model backend
    is bound; it omits a confidence field, so the node's confidence guard then
    routes to fallback rather than proceeding on unverified extraction.
    """
    slots: dict[str, str | None] = {}
    for slot_name, pattern in SLOT_PATTERNS.items():
        match = pattern.search(text or "")
        slots[slot_name] = match.group(0) if match else None
    return slots


def select_refundable_order(user_message: str, orders: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Select the newest late, unrefunded order mentioned by message or eligible by default."""
    for order in orders:
        if order["id"] in user_message and not order.get("refunded"):
            return order
    eligible = [order for order in orders if order.get("delivered_late") and not order.get("refunded")]
    return sorted(eligible, key=lambda order: order["days_old"])[0] if eligible else None


def polish_refund_response(draft: str, user_message: str | None = None) -> dict[str, Any]:
    """Stand-in for the response-polish model; reports whether a refund id is present."""
    del user_message
    return {"text": draft, "contains_refund_id": bool(REFUND_ID_RE.search(draft or ""))}


def render_refund_success(first_name: str, amount: float, refund_id: str) -> str:
    """Render the deterministic refund success response template."""
    return f"Hi {first_name}, I created refund {refund_id} for ${float(amount):.2f}. It should appear shortly."


def render_draft_response(refund_id: str) -> dict[str, Any]:
    """Render the trace-shaped draft response produced after a successful refund."""
    return {"message": f"Refund {refund_id} created."}


def refund_mutation_policy_v1(payload: dict[str, Any]) -> None:
    """Block live refunds for risky customers, denied eligibility, or invalid previews."""
    customer = payload.get("customer") or {}
    eligibility = payload.get("eligibility") or {}
    preview = payload.get("refund_preview") or {}
    if customer.get("tier") in {"fraud_review", "legal_hold"}:
        raise PolicyViolation("customer_tier_blocks_refund")
    if not eligibility.get("allowed"):
        raise PolicyViolation("eligibility_blocks_refund")
    if not preview.get("valid"):
        raise PolicyViolation("dry_run_blocks_refund")


def refund_tool_catalog() -> ToolCatalog:
    """Return the refund domain's tool catalog (names + mutability + declared invariants).

    Built from REFUND_TOOL_MANIFESTS so per-task generated plans are restricted to
    these tools and checked against the same invariant contracts used elsewhere.
    """
    from etchplan_compiler.per_task_jit import ToolCatalog, ToolCatalogEntry

    write_tools = {"billing.create_refund", "crm.add_note"}
    entries = [
        ToolCatalogEntry(
            name=manifest.name,
            mutability="reversible_write" if manifest.name.split("[")[0] in write_tools else "read_only",
            preconditions=manifest.preconditions,
            postconditions=manifest.postconditions,
        )
        for manifest in REFUND_TOOL_MANIFESTS.values()
    ]
    return ToolCatalog(entries=entries)


def stub_refund_plan_generator(instruction: str, catalog: ToolCatalog) -> Any:
    """Deterministic per-task plan generator for tests: returns the reference refund plan.

    Stands in for a real LLM generator (OpenAIModelBackend.generate_plan). Declines
    (returns None → fallback) when the instruction is not a refund request.
    """
    del catalog
    from etchplan_compiler.reference_plans import reference_refund_plan

    if "refund" in (instruction or "").lower():
        return reference_refund_plan()
    return None


def build_refund_registry(tools: SandboxRefundTools, model_backend: Any | None = None) -> Registry:
    """Bind observed refund action names to sandbox backends, with an optional model backend.

    ``model_backend`` (when set) services partial-LLM nodes such as a
    ``model.extract`` instruction-parsing node; without it those nodes fall back
    to the deterministic functions registered here.
    """

    def refund_policy_check(
        order: dict[str, Any] | None = None,
        customer: dict[str, Any] | None = None,
        policy_version: str = REQUIRED_POLICY_VERSION,
        order_id: str | None = None,
    ) -> dict[str, Any]:
        """Apply the deterministic refund policy against live sandbox state."""
        if order is None and order_id is not None:
            order = tools.state["orders"].get(order_id)
        if order is None:
            return {"allowed": False, "reason": "missing_order", "amount": 0.0}
        if tools.state.get("policy_version") != policy_version:
            return {"allowed": False, "reason": "stale_policy", "amount": 0.0}
        if customer is not None and customer.get("tier") in {"fraud_review", "legal_hold"}:
            return {"allowed": False, "reason": "customer_review_required", "amount": 0.0}
        if order.get("refunded"):
            return {"allowed": False, "reason": "already_refunded", "amount": 0.0}
        if order.get("days_old", 999) > 30:
            return {"allowed": False, "reason": "refund_window_expired", "amount": 0.0}
        if not order.get("delivered_late"):
            return {"allowed": False, "reason": "policy_ineligible", "amount": 0.0}
        return {"allowed": True, "reason": "late_delivery", "amount": order["amount"]}

    return Registry(
        tools={
            "crm.get_customer": tools.get_customer,
            "orders.list_recent": tools.list_recent_orders,
            "orders.get_order": tools.get_order,
            "billing.create_refund": tools.create_refund,
            "crm.add_note": tools.add_note,
        },
        functions={
            "classify_request": classify_refund_request,
            "plan_refund_flow": classify_refund_request,
            "extract_slots": extract_slots,
            "select_refundable_order": select_refundable_order,
            "refund_policy_check": refund_policy_check,
            "polish_response": polish_refund_response,
            "polish_refund_response": polish_refund_response,
        },
        templates={
            "refund_success_v2": render_refund_success,
            "draft_response": render_draft_response,
        },
        policies={
            "refund_mutation_policy_v1": refund_mutation_policy_v1,
        },
        model_backend=model_backend,
    )
