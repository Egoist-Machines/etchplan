"""Tests for per-task JIT compilation: generate -> validate-against-catalog+invariants -> execute/fallback.

Safety comes from reject-to-fallback: a generated plan only executes if it uses
only catalog tools, parses as a valid ExecutionPlan (mutation-safety enforced),
and satisfies declared invariant flow. The 'generator' is abstracted as a
callable; here we use deterministic stubs (no LLM) to test every validation path.
"""

from __future__ import annotations

from etchplan_actions.refund_functions import (
    REFUND_TOOL_MANIFESTS,
    build_refund_registry,
    refund_tool_catalog,
    stub_refund_plan_generator,
)
from etchplan_actions.sandbox_refund import SandboxRefundTools, load_default_state
from etchplan_compiler.per_task_jit import compile_per_task, execute_per_task
from etchplan_compiler.reference_plans import reference_refund_plan
from etchplan_runtime.model_backend import StubModelBackend

ELIGIBLE = {"user_message": "Please refund my late order ord_eligible", "customer_id": "cust_eligible"}


def test_valid_generated_plan_is_accepted_and_executes() -> None:
    """A catalog-valid, invariant-satisfying generated refund plan executes to success."""
    catalog = refund_tool_catalog()
    result = compile_per_task("I want a refund for ord_eligible", catalog, stub_refund_plan_generator)
    assert result["accepted"] and result["rejections"] == []
    tools = SandboxRefundTools(load_default_state())
    registry = build_refund_registry(tools, model_backend=StubModelBackend())
    outcome = execute_per_task("I want a refund for ord_eligible", ELIGIBLE, catalog, stub_refund_plan_generator, registry)
    assert outcome["status"] == "success"
    assert tools.state["orders"]["ord_eligible"]["refunded"] is True


def test_generator_declining_routes_to_fallback() -> None:
    """A non-refund instruction makes the stub decline → per-task JIT falls back."""
    catalog = refund_tool_catalog()
    registry = build_refund_registry(SandboxRefundTools(load_default_state()))
    outcome = execute_per_task("what's the weather", {"user_message": "what's the weather"}, catalog, stub_refund_plan_generator, registry)
    assert outcome["status"] == "fallback"
    assert outcome["reason"] == "per_task_jit_rejected"
    assert "generator_declined" in outcome["rejections"]


def test_out_of_catalog_tool_is_rejected() -> None:
    """A generated plan calling a tool not in the catalog is rejected before execution."""
    plan = reference_refund_plan()
    nodes = [n.model_copy(update={"tool": "evil.exfiltrate"}, deep=True) if n.id == "get_customer" else n for n in plan.nodes]
    tampered = plan.model_copy(update={"nodes": nodes}, deep=True)
    result = compile_per_task("refund ord_eligible", refund_tool_catalog(), lambda *_: tampered)
    assert not result["accepted"]
    assert any("out_of_catalog_tools" in r and "evil.exfiltrate" in r for r in result["rejections"])


def test_invariant_violating_plan_is_rejected() -> None:
    """Dropping the dry-run breaks the live refund's declared precondition → rejected."""
    plan = reference_refund_plan()
    no_dryrun = plan.model_copy(update={"nodes": [n for n in plan.nodes if n.id != "dry_run_refund"]}, deep=True)
    result = compile_per_task("refund ord_eligible", refund_tool_catalog(), lambda *_: no_dryrun, extra_manifests=REFUND_TOOL_MANIFESTS)
    assert not result["accepted"]
    assert any("refund_previewed" in r for r in result["rejections"])


def test_mutation_without_gate_dict_is_rejected_by_schema() -> None:
    """A generated DICT plan (the real path) with a live mutation but no gate fails schema validation."""
    plan_dict = reference_refund_plan().model_dump(mode="json")
    plan_dict["nodes"] = [n for n in plan_dict["nodes"] if n["id"] != "mutation_gate"]
    result = compile_per_task("refund ord_eligible", refund_tool_catalog(), lambda *_: plan_dict)
    assert not result["accepted"]
    assert any(r.startswith("schema_invalid") for r in result["rejections"])
