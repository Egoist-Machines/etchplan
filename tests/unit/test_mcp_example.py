"""The MCP BYO reference: tool binding + data-flow join + guards + a policy-gated, idempotent mutation."""

from __future__ import annotations

import pytest
from etchplan_cli.main import _load_obj
from etchplan_runtime.executor import PlanExecutor
from etchplan_runtime.registry import PolicyViolation


def _mcp():
    return (
        _load_obj("examples.mcp.mcp_tools:build_plan")(),
        _load_obj("examples.mcp.mcp_tools:build_registry"),
        _load_obj("examples.mcp.mcp_tools:my_agent"),
    )


def test_mcp_success_joins_customer_id_and_issues_credit() -> None:
    """Eligible customer under the ceiling: the credit's customer_id is JOINED from the lookup step."""
    plan, build_registry, agent = _mcp()
    result = PlanExecutor(plan, registry=build_registry(), fallback_agent=agent).run({"email": "emma@example.com", "amount_usd": 25})
    assert result["status"] == "success"
    # input had only an email; customer_id appears only because it flowed from step 1 into step 3
    assert result["structured"]["customer_id"] == "cus_emma"
    assert result["structured"]["tier"] == "gold"
    assert result["structured"]["credit_id"].startswith("cr_")
    assert result["stats"]["tool_calls"] == 2 and result["stats"]["model_node_calls"] == 0


def test_mcp_policy_gate_blocks_over_ceiling() -> None:
    """A credit above the tier ceiling is blocked by the mutation gate and routed to the agent."""
    plan, build_registry, agent = _mcp()
    result = PlanExecutor(plan, registry=build_registry(), fallback_agent=agent).run({"email": "emma@example.com", "amount_usd": 120})
    assert result["status"] == "fallback"
    assert "exceeds gold ceiling" in result["reason"]
    assert result["agent_result"]["handled_by"] == "original_agent"


def test_mcp_guards_block_ineligible_and_unknown() -> None:
    """Eligibility + existence guards route to the agent before any mutation."""
    plan, build_registry, agent = _mcp()
    ineligible = PlanExecutor(plan, registry=build_registry(), fallback_agent=agent).run({"email": "basic@example.com", "amount_usd": 10})
    assert ineligible["status"] == "fallback" and ineligible["reason"] == "ineligible_tier"
    unknown = PlanExecutor(plan, registry=build_registry(), fallback_agent=agent).run({"email": "nobody@example.com", "amount_usd": 10})
    assert unknown["status"] == "fallback" and unknown["reason"] == "unknown_customer"


def test_mcp_mutation_is_idempotent_within_a_session() -> None:
    """Re-running the same input against the same MCP session returns the same credit (idempotency key)."""
    plan, build_registry, agent = _mcp()
    registry = build_registry()  # one session shared across both runs
    first = PlanExecutor(plan, registry=registry, fallback_agent=agent).run({"email": "emma@example.com", "amount_usd": 25})
    second = PlanExecutor(plan, registry=registry, fallback_agent=agent).run({"email": "emma@example.com", "amount_usd": 25})
    assert first["structured"]["credit_id"] == second["structured"]["credit_id"]


def test_credit_ceiling_policy_unit() -> None:
    """The gate policy raises PolicyViolation above the tier ceiling and passes at/under it."""
    policy = _load_obj("examples.mcp.mcp_tools:credit_ceiling_policy")
    policy({"tier": "gold", "amount_usd": 50})       # at the ceiling: ok
    policy({"tier": "platinum", "amount_usd": 200})  # ok
    with pytest.raises(PolicyViolation):
        policy({"tier": "gold", "amount_usd": 51})
    with pytest.raises(PolicyViolation):
        policy({"tier": "basic", "amount_usd": 1})   # unknown tier -> 0 ceiling


def test_mcp_adapter_surfaces_tool_errors() -> None:
    """registry_from_mcp wraps tools by name; an MCP isError result becomes a node error (-> fallback)."""
    from examples.mcp.mcp_tools import CallToolResult, registry_from_mcp

    class Boom:
        def call_tool(self, name, arguments):
            return CallToolResult(isError=True, structuredContent={"error": "down"})

    registry = registry_from_mcp(Boom(), {"crm.lookup_customer": "crm.lookup_customer"})
    with pytest.raises(RuntimeError):
        registry.call_tool("crm.lookup_customer", {"email": "x"})
