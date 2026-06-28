"""Tests for plan ROI counters and the drift kill-switch."""

from __future__ import annotations

from pathlib import Path

from etchplan_actions.sandbox_refund import SandboxRefundTools, load_default_state
from etchplan_compiler.planner import compile_pattern
from etchplan_ingest.jsonl_importer import read_jsonl
from etchplan_miner.sequence_mining import mine_patterns
from etchplan_runtime.executor import PlanExecutor
from etchplan_store.repository import Repository

ELIGIBLE = {"user_message": "Please refund my late order ord_eligible", "customer_id": "cust_eligible"}
AMBIGUOUS = {"user_message": "Maybe I need help", "customer_id": "cust_eligible"}


def _plan():
    """Compile the toy refund pattern into the synthesized plan."""
    traces = read_jsonl(Path("examples/toy_refund_agent/traces.jsonl"))
    return compile_pattern(mine_patterns(traces, min_support=5)[0])


def test_repository_counts_and_drift_thresholds(tmp_path) -> None:
    """Counters accumulate and drift honors both the ratio ceiling and run floor."""
    repo = Repository(tmp_path / "stats.sqlite")
    try:
        for _ in range(7):
            repo.record_plan_run("plan_x", "success")
        for _ in range(5):
            repo.record_plan_run("plan_x", "fallback")
        stats = repo.plan_run_stats("plan_x")
        assert (stats["invocations"], stats["successes"], stats["fallbacks"]) == (12, 7, 5)
        assert repo.plan_drift_disabled("plan_x", 0.15) is True   # 5/12 > 0.15
        assert repo.plan_drift_disabled("plan_x", 0.50) is False  # 5/12 < 0.50
        # Below the invocation floor, never disabled regardless of ratio.
        for _ in range(3):
            repo.record_plan_run("plan_y", "fallback")
        assert repo.plan_drift_disabled("plan_y", 0.15) is False
    finally:
        repo.close()


def test_executor_records_outcomes_and_kill_switch_engages(tmp_path) -> None:
    """The executor accrues outcomes, then refuses a drift-disabled plan before any tool call."""
    repo = Repository(tmp_path / "drift.sqlite")
    plan = _plan()
    plan_id = plan.metadata.plan_id
    try:
        # Exactly 10 real runs (the min_invocations floor): 8 successes (fresh
        # sandbox state each run so the order is refundable) + 2 fallbacks ->
        # 2/10 = 0.20 > the plan's 0.15 ceiling. Drift only evaluates at the
        # start of a run, so these 10 all execute normally.
        for _ in range(8):
            result = PlanExecutor(plan, SandboxRefundTools(load_default_state()), repository=repo).run(ELIGIBLE)
            assert result["status"] == "success"
        for _ in range(2):
            result = PlanExecutor(plan, SandboxRefundTools(load_default_state()), repository=repo).run(AMBIGUOUS)
            assert result["status"] == "fallback" and result["reason"] != "plan_disabled_by_drift_policy"
        stats_before = repo.plan_run_stats(plan_id)
        assert (stats_before["invocations"], stats_before["successes"], stats_before["fallbacks"]) == (10, 8, 2)
        assert repo.plan_drift_disabled(plan_id, plan.runtime_policies.max_fallback_rate) is True

        # The 11th run is short-circuited by the kill-switch: fallback, no tool
        # calls, and NOT recorded (recording it would make drift self-reinforcing).
        killed = PlanExecutor(plan, SandboxRefundTools(load_default_state()), repository=repo).run(ELIGIBLE)
        assert killed["status"] == "fallback"
        assert killed["reason"] == "plan_disabled_by_drift_policy"
        assert killed["stats"]["tool_calls"] == 0
        stats_after = repo.plan_run_stats(plan_id)
        assert (stats_after["invocations"], stats_after["fallbacks"]) == (10, 2)
    finally:
        repo.close()
