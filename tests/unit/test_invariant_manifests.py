"""Tests for declared-invariant manifests and compositional plan checking."""

from __future__ import annotations

from pathlib import Path

from etchplan_actions.refund_functions import REFUND_TOOL_MANIFESTS
from etchplan_compiler.planner import compile_pattern
from etchplan_compiler.reference_plans import reference_refund_plan
from etchplan_ingest.jsonl_importer import read_jsonl
from etchplan_miner.sequence_mining import mine_patterns
from etchplan_validator.static import check_invariant_composition, validate_static


def _synthesized_plan():
    """Compile the toy refund pattern into the synthesized plan."""
    traces = read_jsonl(Path("examples/toy_refund_agent/traces.jsonl"))
    return compile_pattern(mine_patterns(traces, min_support=5)[0])


def test_reference_and_synthesized_plans_satisfy_declared_invariants() -> None:
    """Both plan flavors compose cleanly under the refund manifests."""
    assert validate_static(reference_refund_plan(), manifests=REFUND_TOOL_MANIFESTS) == []
    assert validate_static(_synthesized_plan(), manifests=REFUND_TOOL_MANIFESTS) == []


def test_missing_dry_run_violates_live_refund_precondition() -> None:
    """Removing the dry-run step breaks the live call's declared preconditions."""
    plan = reference_refund_plan()
    plan = plan.model_copy(update={"nodes": [node for node in plan.nodes if node.id != "dry_run_refund"]}, deep=True)
    errors = check_invariant_composition(plan, REFUND_TOOL_MANIFESTS)
    assert any("refund_previewed" in error for error in errors)


def test_reordered_note_before_refund_violates_preconditions() -> None:
    """Writing the CRM note before the refund exists is caught by composition."""
    plan = reference_refund_plan()
    nodes = list(plan.nodes)
    note = next(node for node in nodes if node.id == "update_crm_note")
    nodes.remove(note)
    nodes.insert(1, note)
    plan = plan.model_copy(update={"nodes": nodes}, deep=True)
    errors = check_invariant_composition(plan, REFUND_TOOL_MANIFESTS)
    assert any("refund_created" in error for error in errors)


def test_undeclared_tools_impose_no_constraint() -> None:
    """Manifests only constrain declared names; unknown tools pass through."""
    plan = reference_refund_plan()
    errors = check_invariant_composition(plan, {})
    assert errors == []
