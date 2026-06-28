"""Tests for synthesized cached tools (the planner cache): compile once, reuse as a tool."""

from __future__ import annotations

import json

from etchplan_actions.refund_functions import build_refund_registry
from etchplan_actions.sandbox_refund import SandboxRefundTools, load_default_state
from etchplan_compiler.tool_cache import CachedTool, ToolCache, register_cached_tools


def _load_check_tool() -> CachedTool:
    """A reusable 'load an order and check refund eligibility' sub-workflow."""
    return CachedTool(
        name="refund.load_and_check",
        inputs=["order_id"],
        nodes=[
            {"id": "load", "type": "tool.call", "tool": "orders.get_order", "args": {"order_id": "{{ inputs.order_id }}"}, "output": {"var": "order"}},
            {"id": "check", "type": "deterministic.function", "function": "refund_policy_check", "args": {"order": "{{ vars.order }}", "policy_version": "refund_policy_2026_04"}, "output": {"var": "eligibility"}},
        ],
        outputs={"structured": {"allowed": "{{ vars.eligibility.allowed }}", "amount": "{{ vars.eligibility.amount }}", "reason": "{{ vars.eligibility.reason }}"}},
    )


def test_cached_tool_runs_its_subplan_as_a_composite_tool() -> None:
    """Registering a cached tool makes it callable; calling it runs the validated sub-plan."""
    cache = ToolCache()
    cache.add(_load_check_tool())
    tools = SandboxRefundTools(load_default_state())
    registry = build_refund_registry(tools)
    register_cached_tools(registry, cache)
    assert "refund.load_and_check" in registry.tools
    result = registry.tools["refund.load_and_check"](order_id="ord_eligible")
    assert result["allowed"] is True
    assert result["amount"] == 24.99
    assert result["reason"] == "late_delivery"


def test_cached_tool_reused_across_calls_is_compile_once() -> None:
    """The same cached sub-plan serves multiple inputs without re-synthesis."""
    cache = ToolCache()
    cache.add(_load_check_tool())
    registry = build_refund_registry(SandboxRefundTools(load_default_state()))
    register_cached_tools(registry, cache)
    eligible = registry.tools["refund.load_and_check"](order_id="ord_eligible")
    old = registry.tools["refund.load_and_check"](order_id="ord_old")  # 80 days -> window expired
    assert eligible["allowed"] is True
    assert old["allowed"] is False and old["reason"] == "refund_window_expired"


def test_tool_cache_json_roundtrip() -> None:
    """The cache persists and reloads (so synthesized tools are reusable across runs)."""
    cache = ToolCache()
    cache.add(_load_check_tool())
    restored = ToolCache.from_json(json.loads(json.dumps(cache.to_json())))
    assert restored.names() == {"refund.load_and_check"}
    assert restored.get("refund.load_and_check").nodes[0]["tool"] == "orders.get_order"
