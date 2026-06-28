"""Tests for the guard-expression evaluator and template resolution."""

from __future__ import annotations

import pytest
from etchplan_runtime.expressions import GuardExpressionError, evaluate_guard
from etchplan_runtime.templating import TemplateResolutionError, resolve_value

CONTEXT = {
    "inputs": {"user_message": "Please refund ord_1", "customer_id": "cust_1"},
    "vars": {
        "request_class": {"intent": "refund_request", "confidence": 0.93},
        "eligibility": {"allowed": True, "reason": "late_delivery", "amount": 24.99},
        "selected_order": {"id": "ord_1"},
        "customer": {"tier": "standard"},
        "empty": None,
    },
    "runtime": {},
}


def test_guard_comparisons() -> None:
    """Each supported operator evaluates against resolved paths."""
    assert evaluate_guard("request_class.confidence >= 0.82", CONTEXT)
    assert not evaluate_guard("request_class.confidence >= 0.95", CONTEXT)
    assert evaluate_guard("eligibility.allowed == true", CONTEXT)
    assert evaluate_guard("selected_order != null", CONTEXT)
    assert evaluate_guard("empty == null", CONTEXT)
    assert evaluate_guard('customer.tier in ["standard"]', CONTEXT)
    assert not evaluate_guard('customer.tier in ["vip"]', CONTEXT)
    assert evaluate_guard("eligibility.amount <= 30", CONTEXT)


def test_guard_missing_path_fails_safe() -> None:
    """Missing paths make guards fail rather than raise or pass."""
    assert not evaluate_guard("nonexistent.field == true", CONTEXT)
    assert not evaluate_guard("request_class.missing >= 0.5", CONTEXT)


def test_guard_rejects_unparseable_expressions() -> None:
    """Unparseable guard expressions raise instead of silently passing."""
    with pytest.raises(GuardExpressionError):
        evaluate_guard("this is not an expression", CONTEXT)


def test_template_resolution_preserves_types_and_interpolates() -> None:
    """Single-token templates return objects; embedded tokens interpolate as text."""
    assert resolve_value("{{ vars.eligibility.amount }}", CONTEXT) == 24.99
    assert resolve_value("{{ vars.selected_order }}", CONTEXT) == {"id": "ord_1"}
    assert resolve_value("refund:{{ vars.selected_order.id }}", CONTEXT) == "refund:ord_1"
    assert resolve_value({"key": "{{ inputs.customer_id }}", "n": 3}, CONTEXT) == {"key": "cust_1", "n": 3}


def test_template_missing_path_raises() -> None:
    """Unresolvable template paths raise so plan bugs become audited fallbacks."""
    with pytest.raises(TemplateResolutionError):
        resolve_value("{{ vars.never_set.field }}", CONTEXT)
