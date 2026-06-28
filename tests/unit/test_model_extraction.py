"""Tests for the paper-style executed plan: LLM only at a model.extract node.

The compiled plan parses task parameters from a natural-language instruction via
a schema-constrained partial-LLM node (here a deterministic StubModelBackend),
then executes deterministically through the generic VM with guards/fallback.
"""

from __future__ import annotations

from pathlib import Path

from etchplan_actions.refund_functions import REFUND_TOOL_MANIFESTS, build_refund_registry
from etchplan_actions.sandbox_refund import SandboxRefundTools, load_default_state
from etchplan_compiler.planner import compile_pattern
from etchplan_ingest.jsonl_importer import read_jsonl
from etchplan_miner.sequence_mining import mine_patterns
from etchplan_runtime.executor import PlanExecutor
from etchplan_runtime.model_backend import StubModelBackend
from etchplan_validator.static import validate_static


def _llm_plan():
    """Compile the toy refund pattern with the partial-LLM extraction node."""
    traces = read_jsonl(Path("examples/toy_refund_agent/traces.jsonl"))
    return compile_pattern(mine_patterns(traces, min_support=5)[0], llm_extraction=True)


def test_compiled_plan_has_partial_llm_extract_node() -> None:
    """The llm_extraction plan emits a model.extract node guarded by confidence."""
    plan = _llm_plan()
    extract = next(node for node in plan.nodes if node.type == "model.extract")
    assert extract.args["schema"]["fields"]  # extracts the mined slots
    assert any("confidence" in g.get("assert", "") for g in extract.guards)
    # Only the extraction (and any classifier) are LLM nodes; the rest is deterministic.
    assert {n.type for n in plan.nodes if n.type.startswith("model.")} <= {"model.extract", "model.classifier", "model.generate"}
    assert validate_static(plan, manifests=REFUND_TOOL_MANIFESTS) == []


def test_executed_plan_solves_via_extracted_params() -> None:
    """The agent runs only the extraction LLM call; deterministic steps complete the refund."""
    tools = SandboxRefundTools(load_default_state())
    registry = build_refund_registry(tools, model_backend=StubModelBackend())
    result = PlanExecutor(_llm_plan(), registry=registry).run(
        {"user_message": "Please refund my late order ord_eligible", "customer_id": "cust_eligible"}
    )
    assert result["status"] == "success"
    assert result["structured"]["order_id"] == "ord_eligible"
    assert tools.state["orders"]["ord_eligible"]["refunded"] is True


def test_low_confidence_extraction_falls_back_without_mutation() -> None:
    """An instruction missing the order id yields low extraction confidence → fallback."""
    tools = SandboxRefundTools(load_default_state())
    registry = build_refund_registry(tools, model_backend=StubModelBackend())
    result = PlanExecutor(_llm_plan(), registry=registry).run(
        {"user_message": "Please refund one of my recent orders", "customer_id": "cust_eligible"}
    )
    assert result["status"] == "fallback"
    assert result["reason"] == "low_extraction_confidence"
    assert result["stats"]["model_node_calls"] >= 1  # the extraction call was made and measured
    assert tools.state["refunds"] == {}  # no mutation on fallback


def test_extract_node_falls_back_safely_without_a_model_backend() -> None:
    """Without a bound backend the extract node degrades to a guarded fallback, never a crash."""
    tools = SandboxRefundTools(load_default_state())
    registry = build_refund_registry(tools)  # no model_backend
    result = PlanExecutor(_llm_plan(), registry=registry).run(
        {"user_message": "Please refund my late order ord_eligible", "customer_id": "cust_eligible"}
    )
    # extract_slots produces no confidence field, so the confidence guard fails -> fallback.
    assert result["status"] == "fallback"
    assert result["reason"] == "low_extraction_confidence"
    assert tools.state["refunds"] == {}
