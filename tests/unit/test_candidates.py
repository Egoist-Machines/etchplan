"""Tests for candidate plan synthesis, dead-read elimination, and replay ranking."""

from __future__ import annotations

from pathlib import Path

from etchplan_actions.refund_functions import REFUND_TOOL_MANIFESTS
from etchplan_actions.replay_harness import RefundReplayHarness
from etchplan_compiler.candidates import eliminate_dead_reads, rank_candidates_by_replay, synthesize_candidate_plans
from etchplan_ingest.jsonl_importer import read_jsonl
from etchplan_miner.sequence_mining import mine_patterns
from etchplan_validator.static import validate_static


def _toy_traces():
    """Load the 20 deterministic toy refund traces."""
    return read_jsonl(Path("examples/toy_refund_agent/traces.jsonl"))


def test_dead_read_elimination_drops_unconsumed_list_recent() -> None:
    """The synthesized plan's unconsumed orders.list_recent read is eliminated."""
    traces = _toy_traces()
    candidates = synthesize_candidate_plans(mine_patterns(traces, min_support=5)[0])
    assert len(candidates) == 2
    canonical, lean = candidates
    canonical_tools = [node.tool for node in canonical.nodes if node.type == "tool.call"]
    lean_tools = [node.tool for node in lean.nodes if node.type == "tool.call"]
    assert "orders.list_recent" in canonical_tools
    assert "orders.list_recent" not in lean_tools
    assert len(lean_tools) == len(canonical_tools) - 1
    # The lean variant still satisfies legacy static rules and declared invariants.
    assert validate_static(lean, manifests=REFUND_TOOL_MANIFESTS) == []


def test_mutating_and_consumed_nodes_are_never_eliminated() -> None:
    """Elimination only touches read-only nodes with unconsumed outputs."""
    traces = _toy_traces()
    canonical = synthesize_candidate_plans(mine_patterns(traces, min_support=5)[0])[0]
    lean = eliminate_dead_reads(canonical)
    kept = {node.id for node in lean.nodes}
    assert any(node.id in kept for node in canonical.nodes if node.is_mutating_live())
    assert "orders_get_order" in kept  # consumed by guards and flow bindings
    assert "extract_slots" in kept


def test_replay_ranking_prefers_lean_candidate_at_equal_safety() -> None:
    """The measured ranking picks the variant with fewer tool calls when safety ties."""
    traces = _toy_traces()
    candidates = synthesize_candidate_plans(mine_patterns(traces, min_support=5)[0])
    ranked = rank_candidates_by_replay(candidates, traces, RefundReplayHarness())
    winner_plan, winner_run = ranked[0]
    runner_plan, runner_run = ranked[1]
    assert winner_plan.metadata.name.endswith("_lean")
    assert winner_run.forbidden_diffs == 0 and runner_run.forbidden_diffs == 0
    assert winner_run.success_delta == runner_run.success_delta == 0.0
    winner_tools = {m.name: m.value for m in winner_run.metrics}["compiled_tool_calls"]
    runner_tools = {m.name: m.value for m in runner_run.metrics}["compiled_tool_calls"]
    assert winner_tools < runner_tools
