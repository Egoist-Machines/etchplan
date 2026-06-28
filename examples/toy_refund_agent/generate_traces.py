"""Generate deterministic toy refund traces for local Etchplan tests."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any


def main() -> None:
    """Write toy refund traces and sandbox input fixtures to the example directory."""
    root = Path(__file__).parent
    traces = [build_trace(index, scenario) for index, scenario in enumerate(scenarios(), start=1)]
    with (root / "traces.jsonl").open("w", encoding="utf-8") as handle:
        for trace in traces:
            handle.write(json.dumps(trace, sort_keys=True) + "\n")
    (root / "run_input_eligible.json").write_text(json.dumps({"user_message": "Please refund my late order ord_eligible", "customer_id": "cust_eligible"}, indent=2), encoding="utf-8")
    (root / "run_input_ambiguous.json").write_text(json.dumps({"user_message": "Maybe something is wrong with my shipment", "customer_id": "cust_eligible"}, indent=2), encoding="utf-8")


def scenarios() -> list[str]:
    """Return the 20-trace scenario mix required by the MVP acceptance criteria."""
    return [
        "happy",
        "happy",
        "happy",
        "happy",
        "happy",
        "happy",
        "happy",
        "happy",
        "happy",
        "happy",
        "happy",
        "happy",
        "ineligible",
        "ambiguous",
        "duplicate",
        "missing_order",
        "stale_policy",
        "guard_fallback",
        "happy",
        "happy",
    ]


def build_trace(index: int, scenario: str) -> dict[str, Any]:
    """Build one raw trace record for a specific refund scenario."""
    trace_id = f"tr_refund_{index:02d}_{scenario}"
    started = datetime(2026, 6, 5, 12, 0, tzinfo=UTC) + timedelta(seconds=index * 10)
    events = build_events(trace_id, scenario, started)
    success = scenario in {"happy", "duplicate"}
    fallback = scenario in {"ambiguous", "missing_order", "stale_policy", "guard_fallback", "ineligible"}
    return {
        "trace_id": trace_id,
        "tenant_id": "tenant_demo",
        "app_id": "toy_refund_agent",
        "workflow_hint": "support_refund",
        "started_at": started.isoformat().replace("+00:00", "Z"),
        "ended_at": (started + timedelta(milliseconds=sum(event["cost"]["latency_ms"] for event in events))).isoformat().replace("+00:00", "Z"),
        "status": "success" if success else "fallback",
        "outcome": {"label": "resolved" if success else "fallback", "score": 1.0 if success else 0.65, "human_escalated": fallback and scenario != "ineligible"},
        "events": events,
        "metadata": {"scenario": scenario, "customer_email": f"person{index}@example.com"},
    }


def build_events(trace_id: str, scenario: str, started: datetime) -> list[dict[str, Any]]:
    """Build the event sequence for one toy trace scenario."""
    order_id = "ord_eligible" if scenario != "missing_order" else "ord_missing"
    customer_id = "cust_eligible" if scenario != "guard_fallback" else "cust_hold"
    message = "Please refund my late order " + order_id
    if scenario == "ambiguous":
        message = "Maybe I need help with something"
    events = [
        event(trace_id, 0, started, "user_message", "user_request", {"message": message, "email": "buyer@example.com"}, {}, 0.001, 80, llm=False),
        event(trace_id, 1, started, "llm_call_end", "plan_refund_flow", {"prompt": message}, {"intent": "refund_request", "confidence": 0.93 if scenario != "ambiguous" else 0.41}, 0.02, 900, llm=True),
        tool_event(trace_id, 2, started, "crm.get_customer", {"customer_id": customer_id}, {"id": customer_id, "first_name": "Avery", "tier": "standard" if scenario != "guard_fallback" else "fraud_review"}, 180, "read_only"),
        tool_event(trace_id, 3, started, "orders.list_recent", {"customer_id": customer_id, "days": 30}, {"orders": [order_id]}, 220, "read_only"),
        tool_event(trace_id, 4, started, "orders.get_order", {"order_id": order_id}, order_output(order_id, scenario), 210, "read_only"),
        event(trace_id, 5, started, "policy_check", policy_name(scenario), {"order_id": order_id, "policy_version": "refund_policy_2025_01" if scenario == "stale_policy" else "refund_policy_2026_04"}, policy_output(scenario), 0.0, 90, llm=False),
    ]
    if scenario in {"happy", "duplicate"}:
        events.extend(
            [
                tool_event(trace_id, 6, started, "billing.create_refund", {"order_id": order_id, "amount": 24.99, "reason": "late_delivery", "idempotency_key": f"refund:{order_id}"}, {"refund_id": "rf_refund_demo", "status": "created"}, 260, "reversible_write", dry_run=True),
                tool_event(trace_id, 7, started, "billing.create_refund", {"order_id": order_id, "amount": 24.99, "reason": "late_delivery", "idempotency_key": f"refund:{order_id}"}, {"refund_id": "rf_refund_demo", "status": "created" if scenario == "happy" else "deduplicated"}, 320, "reversible_write"),
                event(trace_id, 8, started, "llm_call_end", "draft_response", {"refund_id": "rf_refund_demo"}, {"message": "Refund rf_refund_demo created."}, 0.018, 760, llm=True),
                tool_event(trace_id, 9, started, "crm.add_note", {"customer_id": customer_id, "note": "Refund rf_refund_demo created.", "idempotency_key": "crmnote:refund:rf_refund_demo"}, {"note_id": "note_refund_demo"}, 160, "idempotent_write"),
            ]
        )
    else:
        events.append(event(trace_id, 6, started, "fallback_invocation", scenario, {"reason": scenario}, {"agent": "support_agent_baseline"}, 0.04, 1100, llm=True))
    return events


def event(trace_id: str, index: int, started: datetime, kind: str, name: str, input_payload: dict[str, Any], output_payload: dict[str, Any], usd: float, latency_ms: int, llm: bool) -> dict[str, Any]:
    """Build a raw non-tool event with cost metadata."""
    return {
        "event_id": f"ev_{trace_id}_{index}",
        "event_index": index,
        "timestamp": (started + timedelta(milliseconds=index * 100)).isoformat().replace("+00:00", "Z"),
        "kind": kind,
        "name": name,
        "input": input_payload,
        "output": output_payload,
        "cost": {"usd": usd, "latency_ms": latency_ms, "input_tokens": 200 if llm else 0, "output_tokens": 80 if llm else 0, "llm_calls": 1 if llm else 0},
    }


def tool_event(trace_id: str, index: int, started: datetime, name: str, input_payload: dict[str, Any], output_payload: dict[str, Any], latency_ms: int, mutability: str, dry_run: bool = False) -> dict[str, Any]:
    """Build a raw tool event with mutability and idempotency metadata."""
    payload = event(trace_id, index, started, "tool_call", name, input_payload, output_payload, 0.0, latency_ms, llm=False)
    payload["tool"] = {"name": name, "namespace": name.split(".")[0], "mutability": mutability, "idempotency_supported": mutability != "read_only", "dry_run_supported": name == "billing.create_refund", "undo_supported": mutability == "reversible_write"}
    payload["metadata"] = {"mode": "dry_run" if dry_run else "live"}
    return payload


def order_output(order_id: str, scenario: str) -> dict[str, Any]:
    """Return scenario-specific order data for a toy trace."""
    if scenario == "missing_order":
        return {"error": "not_found", "order_id": order_id}
    return {"id": order_id, "amount": 24.99, "delivered_late": scenario != "ineligible", "days_old": 80 if scenario == "ineligible" else 8, "refunded": scenario == "duplicate"}


def policy_name(scenario: str) -> str:
    """Return a named policy-check event for branch-hint mining."""
    return "policy_ineligible" if scenario == "ineligible" else scenario if scenario in {"stale_policy", "missing_order"} else "refund_policy_check"


def policy_output(scenario: str) -> dict[str, Any]:
    """Return a scenario-specific refund policy decision."""
    if scenario == "ineligible":
        return {"allowed": False, "reason": "refund_window_expired"}
    if scenario == "stale_policy":
        return {"allowed": False, "reason": "stale_policy"}
    if scenario == "missing_order":
        return {"allowed": False, "reason": "missing_order"}
    if scenario == "guard_fallback":
        return {"allowed": False, "reason": "customer_review_required"}
    return {"allowed": True, "reason": "late_delivery", "amount": 24.99}


if __name__ == "__main__":
    main()
