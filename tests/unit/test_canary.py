"""Canary rollout: serve the routine to a stable hash-based slice of inputs, the agent to the rest."""

from __future__ import annotations

from etchplan_cli.main import _load_obj
from etchplan_runtime.executor import PlanExecutor


def _byo():
    return (
        _load_obj("examples.byo.my_tools:build_plan")(),
        _load_obj("examples.byo.my_tools:build_registry")(),
        _load_obj("examples.byo.my_tools:my_agent"),
    )


def test_canary_full_serves_routine() -> None:
    """At 100% the routine always serves."""
    plan, registry, agent = _byo()
    result = PlanExecutor(plan, registry=registry, fallback_agent=agent, canary=True, canary_pct=100).run({"city": "London"})
    assert result["status"] == "success"
    assert result["canary"] == {"in_band": True, "percentage": 100}
    assert result["stats"]["model_node_calls"] == 0


def test_canary_zero_holds_back_to_agent() -> None:
    """At 0% every request is held back to the agent (canary_holdback)."""
    plan, registry, agent = _byo()
    result = PlanExecutor(plan, registry=registry, fallback_agent=agent, canary=True, canary_pct=0).run({"city": "London"})
    assert result["status"] == "fallback"
    assert result["reason"] == "canary_holdback"
    assert result["served"] == "agent"
    assert result["canary"] == {"in_band": False, "percentage": 0}
    assert result["agent_result"]["handled_by"] == "original_agent"


def test_canary_decision_is_stable_per_input() -> None:
    """The same input always takes the same path (reproducible, idempotency-safe rollout)."""
    plan, registry, agent = _byo()
    ex = PlanExecutor(plan, registry=registry, fallback_agent=agent, canary=True, canary_pct=50)
    first = ex._in_canary({"city": "London"}, 50)
    for _ in range(5):
        assert ex._in_canary({"city": "London"}, 50) is first
        assert ex._in_canary({"city": "Cairo"}, 50) == ex._in_canary({"city": "Cairo"}, 50)


def test_canary_distribution_is_roughly_the_percentage() -> None:
    """Across many distinct inputs, ~pct% land in-band (loose bound; hashing isn't perfectly uniform)."""
    plan, registry, agent = _byo()
    ex = PlanExecutor(plan, registry=registry, fallback_agent=agent, canary=True, canary_pct=30)
    in_band = sum(ex._in_canary({"city": f"city_{i}"}, 30) for i in range(400))
    assert 0.20 < in_band / 400 < 0.40  # target 0.30


def test_canary_defaults_to_plan_policy_percentage() -> None:
    """With no override, the canary band comes from the plan's runtime_policies.canary_percentage."""
    plan, registry, agent = _byo()
    plan.runtime_policies.canary_percentage = 100
    ex = PlanExecutor(plan, registry=registry, fallback_agent=agent, canary=True)
    assert ex._canary_percentage() == 100
    assert ex.run({"city": "London"})["canary"]["in_band"] is True
