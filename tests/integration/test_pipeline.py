"""Integration test for import, mine, compile, validate, and sandbox run."""

from __future__ import annotations

import json
from pathlib import Path

from etchplan_actions.replay_harness import RefundReplayHarness
from etchplan_actions.sandbox_refund import SandboxRefundTools, load_default_state
from etchplan_compiler.planner import compile_pattern
from etchplan_evals.reports import compile_safety_report
from etchplan_ingest.benchmark_importers import (
    compact_trace_sample,
    load_benchmark_fixture,
    load_modal_benchmark_report,
)
from etchplan_ingest.jsonl_importer import read_jsonl
from etchplan_miner.sequence_mining import mine_patterns
from etchplan_runtime.executor import PlanExecutor
from etchplan_store.repository import Repository
from etchplan_validator.executed_replay import validate_plan_by_execution


def test_import_mine_compile_validate_run_pipeline(tmp_path) -> None:
    """Full local pipeline preserves refund success while measurably reducing replay cost."""
    repo = Repository(tmp_path / "pipeline.sqlite")
    try:
        traces = read_jsonl(Path("examples/toy_refund_agent/traces.jsonl"))
        for trace in traces:
            repo.upsert_trace(trace)
        patterns = mine_patterns(repo.list_traces(), min_support=5)
        plan = compile_pattern(patterns[0])
        report = validate_plan_by_execution(plan, repo.list_traces(), RefundReplayHarness())
        result = PlanExecutor(plan, SandboxRefundTools(load_default_state(), repository=repo), repository=repo).run({"user_message": "Please refund my late order ord_eligible", "customer_id": "cust_eligible"})
        assert report.measurement_mode == "executed_sandbox_replay"
        assert report.cost_delta < 0
        assert report.latency_delta < 0
        assert report.forbidden_diffs == 0
        assert result["status"] == "success"
    finally:
        repo.close()


def test_benchmark_report_import_mines_compile_safety(tmp_path) -> None:
    """A compact benchmark report imports, mines repeats, and reports compile safety."""
    source_trace = load_benchmark_fixture(Path("examples/benchmarks/workarena/fixture.json"), "workarena")[0]
    traces = []
    for index in range(3):
        trace = source_trace.model_copy(update={"trace_id": f"workarena_report_{index}"}, deep=True)
        trace.events = [event.model_copy(update={"trace_id": trace.trace_id, "event_id": f"{event.event_id}_{index}"}, deep=True) for event in trace.events]
        traces.append(trace)
    report_path = tmp_path / "workarena_report.json"
    report_path.write_text(
        json.dumps(
            {
                "schema_version": "etchplan.benchmark_report.v1",
                "benchmark": "workarena",
                "normalized_trace_sample": compact_trace_sample(traces),
            }
        ),
        encoding="utf-8",
    )
    _, loaded = load_modal_benchmark_report(report_path)
    repo = Repository(tmp_path / "benchmark.sqlite")
    try:
        for trace in loaded:
            repo.upsert_trace(trace)
        patterns = mine_patterns(repo.list_traces(), min_support=2)
        safety = compile_safety_report(patterns, repo.list_traces(), min_compile_support=5)
        assert patterns[0].support == 3
        assert safety["status"] == "not_safe_to_compile"
        assert any("browser_task" in reason for reason in safety["reasons"])
        assert {blocker["label"] for blocker in safety["blockers"]} >= {"insufficient_support", "out_of_bounds_risk"}
    finally:
        repo.close()
