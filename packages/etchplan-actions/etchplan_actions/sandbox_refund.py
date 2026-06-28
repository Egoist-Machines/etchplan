# SPDX-License-Identifier: Apache-2.0
"""Deterministic sandbox refund tools used by tests and the local runtime."""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from etchplan_core.hashing import sha256_json
from etchplan_core.ids import stable_id
from etchplan_store.repository import Repository


class SandboxRefundTools:
    """In-memory customer/order/refund backend with idempotent mutating actions."""

    def __init__(self, state: dict[str, Any], repository: Repository | None = None) -> None:
        """Initialize sandbox tools with mutable state and optional idempotency repository."""
        self.state = state
        self.repository = repository

    def get_customer(self, customer_id: str) -> dict[str, Any]:
        """Return one customer profile or raise when the customer is absent."""
        customer = self.state["customers"].get(customer_id)
        if customer is None:
            raise KeyError(f"customer not found: {customer_id}")
        return deepcopy(customer)

    def list_recent_orders(self, customer_id: str, days: int = 30) -> list[dict[str, Any]]:
        """Return recent orders for a customer, ignoring days because fixture state is static."""
        del days
        return [deepcopy(order) for order in self.state["orders"].values() if order["customer_id"] == customer_id]

    def get_order(self, order_id: str) -> dict[str, Any]:
        """Return one order or raise when the order is absent."""
        order = self.state["orders"].get(order_id)
        if order is None:
            raise KeyError(f"order not found: {order_id}")
        return deepcopy(order)

    def create_refund(self, order_id: str, amount: float, reason: str, idempotency_key: str, dry_run: bool = False) -> dict[str, Any]:
        """Create or preview a refund while enforcing idempotency for live writes."""
        order = self.state["orders"].get(order_id)
        if order is None:
            return {"valid": False, "reason": "missing_order"}
        if order.get("refunded"):
            return {"valid": False, "reason": "already_refunded"}
        refund_id = stable_id("rf", {"order_id": order_id, "amount": amount, "reason": reason})
        response = {"id": refund_id, "refund_id": refund_id, "order_id": order_id, "amount": amount, "reason": reason, "status": "created"}
        if dry_run:
            return {"valid": True, "preview": response}
        if self.repository is not None:
            _, response = self.repository.claim_idempotency(idempotency_key, "billing.create_refund", sha256_json({"order_id": order_id, "amount": amount, "reason": reason}), response)
        self.state["refunds"][response["id"]] = deepcopy(response)
        self.state["orders"][order_id]["refunded"] = True
        return response

    def add_note(self, customer_id: str, note: str, idempotency_key: str) -> dict[str, Any]:
        """Append a CRM note once per idempotency key and return the note identifier."""
        response = {"id": stable_id("note", {"customer_id": customer_id, "note": note}), "customer_id": customer_id, "note": note}
        if self.repository is not None:
            _, response = self.repository.claim_idempotency(idempotency_key, "crm.add_note", sha256_json({"customer_id": customer_id, "note": note}), response)
        self.state.setdefault("notes", []).append(deepcopy(response))
        return response


def load_default_state() -> dict[str, Any]:
    """Return deterministic sandbox state for local CLI runs and tests."""
    return {
        "customers": {
            "cust_eligible": {"id": "cust_eligible", "first_name": "Avery", "tier": "standard"},
            "cust_hold": {"id": "cust_hold", "first_name": "Blair", "tier": "fraud_review"},
        },
        "orders": {
            "ord_eligible": {"id": "ord_eligible", "customer_id": "cust_eligible", "amount": 24.99, "delivered_late": True, "days_old": 8, "refunded": False},
            "ord_old": {"id": "ord_old", "customer_id": "cust_eligible", "amount": 13.5, "delivered_late": True, "days_old": 80, "refunded": False},
            "ord_hold": {"id": "ord_hold", "customer_id": "cust_hold", "amount": 30.0, "delivered_late": True, "days_old": 5, "refunded": False},
        },
        "refunds": {},
        "notes": [],
        "policy_version": "refund_policy_2026_04",
    }
