"""Tests for the experimental workflow-script IR and replay gates."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from etchplan_compiler.workflow_script import (
    build_appworld_workflow_script,
    read_workflow_script,
    write_workflow_script_json,
)
from etchplan_core.schemas.pattern import Pattern
from etchplan_core.schemas.workflow_script import WorkflowScript
from etchplan_ingest.benchmark_importers import convert_appworld_task
from etchplan_validator.workflow_script import replay_workflow_script, validate_workflow_script_static


def test_workflow_script_imports_and_replays_appworld_trace(tmp_path) -> None:
    """Workflow scripts can be serialized, imported, statically validated, and replayed."""
    traces = [convert_appworld_task(_appworld_readonly_record(index)) for index in range(3)]
    pattern = _appworld_pattern()
    oracle = {"oracle_type": "task_world_reset_and_readonly_state_equivalence", "state_equivalence": "checked", "traces_with_oracle": 3}
    script = build_appworld_workflow_script(pattern, oracle, blockers=[])
    path = tmp_path / "script.json"
    write_workflow_script_json(script, path)

    loaded = read_workflow_script(path)
    static_blockers = validate_workflow_script_static(loaded)
    replay = replay_workflow_script(loaded, traces)

    assert loaded.metadata.script_version == "etchplan.workflow_script.v0"
    assert static_blockers == []
    assert replay["status"] == "passed"
    assert replay["traces_checked"] == 3


def test_workflow_script_rejects_mutation_without_replay_evidence() -> None:
    """Static validation rejects mutating scripts that lack replay/state evidence."""
    script = WorkflowScript.model_validate(
        {
            "schema_version": "etchplan.workflow_script.v1",
            "kind": "WorkflowScript",
            "metadata": {
                "script_id": "script_mutation_without_evidence",
                "name": "unsafe tau return script",
                "benchmark": "tau_bench",
                "workflow": "tau_return",
                "script_version": "etchplan.workflow_script.v0",
                "source_pattern_ids": ["pattern_return"],
                "replay_oracle_class": "missing",
                "state_equivalence_class": "not_proven",
                "compile_safety_blockers": [],
                "created_at": "2026-06-07T00:00:00+00:00",
            },
            "nodes": [
                {
                    "id": "create_return",
                    "node_type": "deterministic_tool_call",
                    "name": "returns.create_return",
                    "tool": "returns.create_return",
                    "mutability": "reversible_write",
                    "guards": [{"expression": "intent == 'return'", "reason": "narrow return scope"}],
                },
                {"id": "fallback_original_agent", "node_type": "fallback", "name": "fallback_original_agent", "fallback": None},
            ],
            "fallbacks": {"fallback_original_agent": {"type": "original_agent"}},
            "replay_assertions": [{"assertion_type": "tool_sequence", "status": "passed", "evidence": {"sequence": ["returns.create_return"]}}],
        }
    )

    blockers = validate_workflow_script_static(script)

    assert any("lacks mutation replay evidence" in blocker for blocker in blockers)


def test_workflow_script_rejects_open_ended_partial_llm_selector() -> None:
    """Partial LLM nodes must stay closed-world and cannot synthesize selectors."""
    script = WorkflowScript.model_validate(
        {
            "schema_version": "etchplan.workflow_script.v1",
            "kind": "WorkflowScript",
            "metadata": {
                "script_id": "script_open_selector",
                "name": "unsafe selector script",
                "benchmark": "mind2web",
                "workflow": "mind2web_selector",
                "script_version": "etchplan.workflow_script.v0",
                "source_pattern_ids": ["pattern_selector"],
                "replay_oracle_class": "offline_action_trace_only",
                "state_equivalence_class": "no_live_state_oracle",
                "compile_safety_blockers": [],
                "created_at": "2026-06-07T00:00:00+00:00",
            },
            "nodes": [
                {
                    "id": "generate_selector_plan",
                    "node_type": "partial_llm",
                    "name": "generate_selector_plan",
                    "llm": {
                        "provider": "openai",
                        "model": "gpt-4o-mini",
                        "temperature": 0.0,
                        "response_format": "json_schema",
                        "output_schema": {
                            "type": "object",
                            "properties": {"selector": {"type": "string"}, "confidence": {"type": "number"}},
                            "required": ["selector", "confidence"],
                            "additionalProperties": False,
                        },
                        "redacted_input_fields": ["tag", "role"],
                        "min_confidence": 0.8,
                    },
                },
                {"id": "fallback_original_agent", "node_type": "fallback", "name": "fallback_original_agent", "fallback": None},
            ],
            "fallbacks": {"fallback_original_agent": {"type": "original_agent"}},
            "replay_assertions": [{"assertion_type": "redaction", "status": "passed", "evidence": {"raw_html_committed": False}}],
        }
    )

    blockers = validate_workflow_script_static(script)

    assert any("closed enum" in blocker for blocker in blockers)
    assert any("open-ended planning or selector generation" in blocker for blocker in blockers)


def _appworld_pattern() -> Pattern:
    """Return a compact AppWorld pattern matching the readonly test trace sequence."""
    return Pattern.model_validate(
        {
            "pattern_id": "pattern_appworld_readonly_test",
            "workflow_hint": "appworld_readonly_gmail_messages_inspection",
            "steps": [
                {
                    "position": 1,
                    "fingerprint": "f1",
                    "event_kind": "api_request",
                    "name": "appworld.load_task",
                    "canonical_action": "api_request:appworld.load_task(task_id)",
                },
                {
                    "position": 2,
                    "fingerprint": "f2",
                    "event_kind": "api_request",
                    "name": "appworld.inspect_api_docs",
                    "canonical_action": "api_request:appworld.inspect_api_docs(task_id)",
                },
            ],
            "support": 3,
            "trace_ids": ["appworld_readonly_0", "appworld_readonly_1", "appworld_readonly_2"],
            "success_rate": 1.0,
            "avg_cost_usd": 0.0,
            "avg_latency_ms": 650.0,
            "avg_tool_calls": 2.0,
            "avg_llm_calls": 0.0,
            "opportunity_score": 2.65,
        }
    )


def _appworld_readonly_record(index: int) -> dict[str, object]:
    """Build one compact read-only AppWorld trace for script replay."""
    started_at = datetime(2026, 6, 5, tzinfo=UTC) + timedelta(minutes=index)
    return {
        "trace_id": f"appworld_readonly_{index}",
        "workflow_hint": "appworld_readonly_gmail_messages_inspection",
        "started_at": started_at.isoformat(),
        "ended_at": (started_at + timedelta(seconds=3)).isoformat(),
        "outcome": {"label": "world_executed", "score": 1.0, "human_escalated": False},
        "steps": [
            {"kind": "api_request", "name": "appworld.load_task", "input": {"task_id": f"task_{index}"}, "output": {}, "tool": {"name": "appworld.load_task", "namespace": "appworld", "mutability": "read_only"}},
            {"kind": "api_request", "name": "appworld.inspect_api_docs", "input": {"task_id": f"task_{index}"}, "output": {}, "tool": {"name": "appworld.inspect_api_docs", "namespace": "appworld", "mutability": "read_only"}},
        ],
        "metadata": {"appworld_execution_status": "world_executed", "state_equivalence_checked": True},
    }
