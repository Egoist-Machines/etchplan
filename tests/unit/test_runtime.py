"""Sandbox runtime tests for the generic VM: guards, fallback, audit, idempotency."""

from __future__ import annotations

from pathlib import Path

import pytest
from etchplan_actions.refund_functions import build_refund_registry
from etchplan_actions.sandbox_refund import SandboxRefundTools, load_default_state
from etchplan_compiler.planner import compile_pattern
from etchplan_compiler.reference_plans import reference_refund_plan
from etchplan_ingest.jsonl_importer import read_jsonl
from etchplan_miner.sequence_mining import mine_patterns
from etchplan_runtime.executor import PlanExecutor
from etchplan_store.repository import Repository

ELIGIBLE_INPUT = {"user_message": "Please refund my late order ord_eligible", "customer_id": "cust_eligible"}
AMBIGUOUS_INPUT = {"user_message": "Maybe I need help", "customer_id": "cust_eligible"}


def _synthesized_plan() -> object:
    """Compile the toy refund pattern into the synthesized plan used by runtime tests."""
    traces = read_jsonl(Path("examples/toy_refund_agent/traces.jsonl"))
    return compile_pattern(mine_patterns(traces, min_support=5)[0])


def test_runtime_creates_refund_and_audit_record(tmp_path) -> None:
    """Synthesized plan execution creates one refund and records mutation audit entries."""
    repo = Repository(tmp_path / "runtime.sqlite")
    try:
        tools = SandboxRefundTools(load_default_state(), repository=repo)
        result = PlanExecutor(_synthesized_plan(), tools, repository=repo).run(ELIGIBLE_INPUT)
        assert result["status"] == "success"
        assert result["structured"]["order_id"] == "ord_eligible"
        assert len(result["audit"]) >= 2
        assert result["stats"]["tool_calls"] >= 5
    finally:
        repo.close()


def test_runtime_falls_back_on_ambiguous_request(tmp_path) -> None:
    """Low-confidence ambiguous input falls back before any tool call or mutation."""
    repo = Repository(tmp_path / "fallback.sqlite")
    try:
        tools = SandboxRefundTools(load_default_state(), repository=repo)
        result = PlanExecutor(_synthesized_plan(), tools, repository=repo).run(AMBIGUOUS_INPUT)
        assert result["status"] == "fallback"
        assert result["reason"].startswith("low_confidence")
        assert result["stats"]["tool_calls"] == 0
        assert tools.state["refunds"] == {}
    finally:
        repo.close()


def test_reference_plan_runs_on_generic_vm(tmp_path) -> None:
    """The hand-written reference plan executes through the domain-free interpreter."""
    repo = Repository(tmp_path / "reference.sqlite")
    try:
        tools = SandboxRefundTools(load_default_state(), repository=repo)
        result = PlanExecutor(reference_refund_plan(), tools, repository=repo).run(ELIGIBLE_INPUT)
        assert result["status"] == "success"
        assert result["structured"]["order_id"] == "ord_eligible"
        assert "rf_" in result["response"]
    finally:
        repo.close()


def test_reference_plan_falls_back_with_specific_reasons(tmp_path) -> None:
    """Reference plan guard reasons surface through the generic evaluator."""
    repo = Repository(tmp_path / "reasons.sqlite")
    try:
        tools = SandboxRefundTools(load_default_state(), repository=repo)
        result = PlanExecutor(reference_refund_plan(), tools, repository=repo).run(AMBIGUOUS_INPUT)
        assert result["status"] == "fallback"
        assert result["reason"] == "low_intent_confidence"
    finally:
        repo.close()


def test_quality_guard_recovers_with_unpolished_template_not_self_heal() -> None:
    """A failing response-quality guard routes to the deterministic draft.

    Regression test for the old executor, which rewrote contains_refund_id to
    True instead of failing the guard. The guard must fail, the recovery must
    be recorded, and the returned response must be the trusted draft.
    """
    tools = SandboxRefundTools(load_default_state())
    registry = build_refund_registry(tools)
    registry.functions["polish_response"] = lambda draft, user_message: {"text": "Apologies, please contact support.", "contains_refund_id": False}
    executor = PlanExecutor(reference_refund_plan(), registry=registry)
    result = executor.run(ELIGIBLE_INPUT)
    assert result["status"] == "success"
    assert result["recovery"]["fallback"] == "use_unpolished_template"
    assert result["recovery"]["reason"] == "missing_refund_id_in_polished_response"
    assert "rf_" in result["response"]
    assert "Apologies" not in result["response"]


def test_fallback_agent_is_actually_invoked() -> None:
    """When a fallback agent is bound, guard failure invokes it and returns its result."""
    calls: list[dict] = []

    def fallback_agent(inputs: dict, reason: str) -> dict:
        calls.append({"inputs": inputs, "reason": reason})
        return {"status": "handled_by_baseline", "answer": "a human-quality reply"}

    tools = SandboxRefundTools(load_default_state())
    executor = PlanExecutor(_synthesized_plan(), tools, fallback_agent=fallback_agent)
    result = executor.run(AMBIGUOUS_INPUT)
    assert result["status"] == "fallback"
    assert result["agent_result"]["status"] == "handled_by_baseline"
    assert len(calls) == 1 and calls[0]["reason"].startswith("low_confidence")


def test_idempotency_blocks_same_key_with_different_request(tmp_path) -> None:
    """Idempotency storage rejects a different mutation request for an existing key."""
    repo = Repository(tmp_path / "idempotency.sqlite")
    try:
        tools = SandboxRefundTools(load_default_state(), repository=repo)
        tools.create_refund("ord_eligible", 24.99, "late_delivery", "refund:ord_eligible")
        with pytest.raises(ValueError):
            tools.create_refund("ord_old", 13.5, "late_delivery", "refund:ord_eligible")
    finally:
        repo.close()
