"""Tests for subsequence mining, plan synthesis, learned guards, and measured validation."""

from __future__ import annotations

from pathlib import Path

from etchplan_actions.replay_harness import RefundReplayHarness
from etchplan_compiler.planner import compile_pattern
from etchplan_compiler.serializer import write_plan_yaml
from etchplan_ingest.jsonl_importer import read_jsonl
from etchplan_miner.sequence_mining import align_subsequence, mine_patterns
from etchplan_validator.executed_replay import validate_plan_by_execution
from etchplan_validator.replay import validate_plan
from etchplan_validator.static import validate_static


def _toy_traces():
    """Load the 20 deterministic toy refund traces."""
    return read_jsonl(Path("examples/toy_refund_agent/traces.jsonl"))


def test_mining_finds_refund_workflow_and_synthesis_inserts_guards(tmp_path) -> None:
    """Mining produces a refund pattern that synthesizes to guarded valid YAML."""
    patterns = mine_patterns(_toy_traces(), min_support=5)
    pattern = patterns[0]
    plan = compile_pattern(pattern)
    out = tmp_path / "plan.yaml"
    write_plan_yaml(plan, out)
    assert pattern.support >= 5
    assert plan.metadata.plan_id == "plan_refund_fast_path"
    assert validate_static(plan) == []
    assert "mutation_gate" in out.read_text(encoding="utf-8")
    # The plan is synthesized from the mined steps, not a hand-written template.
    assert pattern.pattern_id in plan.metadata.source_patterns
    tool_nodes = [node for node in plan.nodes if node.type == "tool.call"]
    assert {node.tool for node in tool_nodes} == {"crm.get_customer", "orders.list_recent", "orders.get_order", "billing.create_refund", "crm.add_note"}


def test_mining_learns_guards_and_bindings_from_traces() -> None:
    """Learned guards and data-flow bindings come from trace evidence, not templates."""
    pattern = mine_patterns(_toy_traces(), min_support=5)[0]
    learned = {(guard["step_name"], guard["field"]): guard for guard in pattern.metadata["learned_guards"]}
    confidence = learned[("plan_refund_flow", "confidence")]
    assert confidence["kind"] == "min_threshold"
    assert 0.41 < confidence["threshold"] < 0.93
    assert learned[("refund_policy_check", "allowed")]["kind"] == "bool"
    tier = learned[("crm.get_customer", "tier")]
    assert tier["kind"] == "categorical" and tier["safe_values"] == ["standard"]
    assert pattern.metadata["slot_bindings"]["order_id"] == "extract:order_id"
    assert pattern.metadata["slot_bindings"]["customer_id"] == "ambient:customer_id"
    assert pattern.metadata["unbound_args"] == []


def test_align_subsequence_matches_any_offset_with_bounded_gaps() -> None:
    """Alignment embeds patterns at any offset, tolerating bounded gaps."""
    assert align_subsequence(("a", "b"), ["x", "a", "q", "b", "z"], max_gap=2) == [1, 3]
    assert align_subsequence(("a", "b"), ["x", "a", "q", "q", "q", "b"], max_gap=2) == [1]


def test_mining_finds_shared_workflow_at_different_offsets() -> None:
    """A workflow preceded by different per-trace noise is still mined with full support.

    Prefix-only mining (the previous algorithm) would credit this pattern with
    support 1 because only one trace starts with it.
    """
    from etchplan_ingest.normalizer import normalize_trace

    def tool_step(name: str) -> dict:
        return {
            "kind": "tool_call",
            "name": name,
            "input": {"q": "x"},
            "output": {"ok": True},
            "cost": {"latency_ms": 50},
            "tool": {"name": name, "namespace": "t", "mutability": "read_only"},
        }

    def raw_trace(trace_id: str, prefix_tools: list[str]) -> dict:
        return {
            "trace_id": trace_id,
            "workflow_hint": "offset_demo",
            "started_at": "2026-06-01T00:00:00Z",
            "ended_at": "2026-06-01T00:00:05Z",
            "status": "success",
            "outcome": {"label": "done", "score": 1.0},
            "events": [tool_step(name) for name in prefix_tools + ["core.read_a", "core.read_b"]],
        }

    traces = [
        normalize_trace(raw_trace("t1", ["noise.alpha"])),
        normalize_trace(raw_trace("t2", [])),
        normalize_trace(raw_trace("t3", ["noise.beta", "noise.gamma"])),
    ]
    patterns = mine_patterns(traces, min_support=3)
    core = [p for p in patterns if [s.name for s in p.steps] == ["core.read_a", "core.read_b"]]
    assert core and core[0].support == 3


def test_mining_records_divergence_branch_hints() -> None:
    """Traces that share a prefix but diverge are recorded as branch hints."""
    pattern = mine_patterns(_toy_traces(), min_support=5)[0]
    assert pattern.metadata["diverging_trace_count"] > 0
    assert any(hint.startswith("diverges_before:") for hint in pattern.branch_hints)


def test_executed_replay_measures_savings_and_safety() -> None:
    """Measured validation executes the plan per trace-derived case in the sandbox."""
    traces = _toy_traces()
    plan = compile_pattern(mine_patterns(traces, min_support=5)[0])
    harness = RefundReplayHarness()
    assert harness.supports_plan(plan)
    run = validate_plan_by_execution(plan, traces, harness)
    assert run.measurement_mode == "executed_sandbox_replay"
    assert run.traces_evaluated == 20
    assert run.success_delta == 0.0  # measured agreement, not assumed parity
    assert run.cost_delta < 0
    assert run.latency_delta < 0
    assert run.llm_call_delta < 0
    assert run.fallback_rate == 0.3
    assert run.forbidden_diffs == 0
    assert run.duplicate_writes == 0
    provenance = {metric.name: metric.provenance for metric in run.metrics}
    assert provenance["compiled_tool_calls"] == "measured"
    assert provenance["baseline_cost_usd"] == "recorded"
    assert len(run.details["cases"]) == 20


def test_estimator_path_is_labeled_assumed_not_measured() -> None:
    """The quarantined estimator must label its compiled-side numbers as assumptions."""
    traces = _toy_traces()
    plan = compile_pattern(mine_patterns(traces, min_support=5)[0])
    run = validate_plan(plan, traces)
    assert run.measurement_mode == "estimator_v0_assumed"
    assert run.details["success_delta_basis"].startswith("assumed")
    provenance = {metric.name: metric.provenance for metric in run.metrics}
    assert provenance["compiled_cost_usd"] == "assumed"
    assert provenance["baseline_cost_usd"] == "recorded"
