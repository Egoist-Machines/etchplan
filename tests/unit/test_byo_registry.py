"""Bring-your-own-agent loop: `etch run --registry/--fallback` binds user tools to a compiled plan.

Exercises the real CLI resolution path (`_load_obj`, which adds cwd to sys.path) against the shipped
`examples/byo` plan, covering the success path, the guard->fallback path, and bad-spec errors. This is the
OSS launch spine: a generic plan + a generic registry + an optional fallback agent, no benchmark wiring.
"""

from __future__ import annotations

import pytest
import typer
from etchplan_cli.main import _load_obj
from etchplan_runtime.executor import PlanExecutor


def _byo():
    """Resolve the example registry/plan/fallback through the same code path `etch run` uses."""
    build_registry = _load_obj("examples.byo.my_tools:build_registry")
    build_plan = _load_obj("examples.byo.my_tools:build_plan")
    my_agent = _load_obj("examples.byo.my_tools:my_agent")
    return build_plan(), build_registry(), my_agent


def test_load_obj_resolves_module_attrs() -> None:
    """`module:attr` resolves to the referenced callables (factories + fallback)."""
    assert callable(_load_obj("examples.byo.my_tools:build_registry"))
    assert callable(_load_obj("examples.byo.my_tools:build_plan"))
    assert callable(_load_obj("examples.byo.my_tools:my_agent"))


def test_load_obj_rejects_bad_specs() -> None:
    """Missing separator or missing attribute is a user-facing BadParameter, not a raw traceback."""
    with pytest.raises(typer.BadParameter):
        _load_obj("examples.byo.my_tools")  # no ':attr'
    with pytest.raises(typer.BadParameter):
        _load_obj("examples.byo.my_tools:does_not_exist")
    with pytest.raises(typer.BadParameter):
        _load_obj("no.such.module:attr")


def test_byo_success_path_runs_deterministically() -> None:
    """A known city runs the tool + deterministic conversion with zero model calls and populated output."""
    plan, registry, agent = _byo()
    result = PlanExecutor(plan, registry=registry, fallback_agent=agent).run({"city": "London"})
    assert result["status"] == "success"
    assert result["structured"] == {"city": "London", "condition": "cloudy", "fahrenheit": 53.6}
    assert "53.6F" in result["response"]
    assert result["stats"]["model_node_calls"] == 0
    assert result["stats"]["tool_calls"] == 1


def test_byo_guard_routes_to_fallback_agent() -> None:
    """An unknown city fails the guard and invokes the bound fallback agent with the reason."""
    plan, registry, agent = _byo()
    result = PlanExecutor(plan, registry=registry, fallback_agent=agent).run({"city": "Atlantis"})
    assert result["status"] == "fallback"
    assert result["reason"] == "unknown_city"
    assert result["agent"] == "my_agent"  # label reflects the plan's declared fallback, not the refund demo
    assert result["agent_result"]["handled_by"] == "original_agent"
    assert result["agent_result"]["reason"] == "unknown_city"
    assert result["agent_result"]["structured"] == {"city": "Atlantis", "condition": None, "fahrenheit": None}


def test_byo_records_fallback_without_agent() -> None:
    """Without a bound fallback, the guard failure is still recorded (no agent_result, fail-safe)."""
    plan, registry, _ = _byo()
    result = PlanExecutor(plan, registry=registry).run({"city": "Atlantis"})
    assert result["status"] == "fallback"
    assert result["reason"] == "unknown_city"
    assert "agent_result" not in result


def test_shadow_mode_records_agreement_and_serves_agent() -> None:
    """Shadow runs the routine + agent, records a match when they agree, and serves the agent's answer."""
    plan, registry, agent = _byo()
    result = PlanExecutor(plan, registry=registry, fallback_agent=agent, shadow=True).run({"city": "London"})
    assert result["status"] == "shadow"
    assert result["served"] == "agent"
    assert result["shadow"]["verdict"] == "match"  # routine.structured == agent.structured
    assert result["shadow"]["routine_status"] == "success"
    assert result["agent_result"]["structured"]["fahrenheit"] == 53.6
    # the agreement is durable in the audit trail
    assert any(rec["action"] == "shadow_compare" and rec["status"] == "match" for rec in result["audit"])


def test_shadow_mode_flags_mismatch_via_comparator() -> None:
    """A comparator that always disagrees yields a 'mismatch' verdict (the catch-a-bad-routine path)."""
    plan, registry, agent = _byo()
    executor = PlanExecutor(plan, registry=registry, fallback_agent=agent, shadow=True, comparator=lambda r, a: False)
    result = executor.run({"city": "London"})
    assert result["shadow"]["verdict"] == "mismatch"
    assert result["served"] == "agent"


def test_shadow_mode_uncomparable_without_structured_oracle() -> None:
    """Default comparison stays honest: an agent answer with no 'structured' key is 'uncomparable', not a match."""
    plan, registry, _ = _byo()
    executor = PlanExecutor(plan, registry=registry, fallback_agent=lambda inputs, reason=None: {"text": "ok"}, shadow=True)
    result = executor.run({"city": "London"})
    assert result["shadow"]["verdict"] == "uncomparable"


def test_require_approval_gate_routes_draft_plans_to_agent() -> None:
    """A draft (unapproved) plan refuses to serve under --require-approval and routes to the agent."""
    plan, registry, agent = _byo()
    assert plan.metadata.approval_status != "approved"  # the example ships as a draft
    result = PlanExecutor(plan, registry=registry, fallback_agent=agent, require_approval=True).run({"city": "London"})
    assert result["status"] == "fallback"
    assert result["reason"] == "plan_not_approved"
    assert result["served"] == "agent"


def test_require_approval_gate_serves_approved_plans() -> None:
    """Once approved, the routine serves directly under --require-approval (behind the same guards)."""
    plan, registry, agent = _byo()
    plan.metadata.approval_status = "approved"
    result = PlanExecutor(plan, registry=registry, fallback_agent=agent, require_approval=True).run({"city": "London"})
    assert result["status"] == "success"
    assert result["structured"]["fahrenheit"] == 53.6
