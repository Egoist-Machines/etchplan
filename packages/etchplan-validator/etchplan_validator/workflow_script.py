# SPDX-License-Identifier: Apache-2.0
"""Static and trace-replay validation for experimental workflow scripts."""

from __future__ import annotations

from collections import Counter

from etchplan_core.schemas.common import EventKind
from etchplan_core.schemas.trace import Trace
from etchplan_core.schemas.workflow_script import WorkflowScript, WorkflowScriptReplayAssertion


def validate_workflow_script_static(script: WorkflowScript) -> list[str]:
    """Return static workflow-script contract violations that block compilation."""
    blockers: list[str] = []
    node_ids = {node.id for node in script.nodes}
    if len(node_ids) != len(script.nodes):
        blockers.append("script contains duplicate node ids")
    for node in script.nodes:
        if node.node_type in {"deterministic_tool_call", "deterministic_api_call"} and node.mutability != "read_only":
            if not node.guards:
                blockers.append(f"mutating node {node.id} lacks guards")
            if not any(assertion.assertion_type in {"state_equivalence", "reward_outcome"} for assertion in node.replay_assertions + script.replay_assertions):
                blockers.append(f"mutating node {node.id} lacks mutation replay evidence")
        if node.node_type == "partial_llm" and node.llm is not None:
            if node.llm.temperature != 0.0:
                blockers.append(f"partial LLM node {node.id} must use temperature 0.0")
            if not node.llm.redacted_input_fields:
                blockers.append(f"partial LLM node {node.id} must declare redacted input fields")
            if node.llm.min_confidence <= 0.0:
                blockers.append(f"partial LLM node {node.id} must set a positive confidence threshold")
            if not _schema_has_closed_enum(node.llm.output_schema):
                blockers.append(f"partial LLM node {node.id} must expose a closed enum output schema")
            if _looks_like_open_ended_selector(node.id, node.name, node.llm.output_schema):
                blockers.append(f"partial LLM node {node.id} cannot perform open-ended planning or selector generation")
    if not _required_assertions_satisfied(script.replay_assertions):
        blockers.append("one or more required script replay assertions are not satisfied")
    return blockers


def replay_workflow_script(script: WorkflowScript, traces: list[Trace]) -> dict[str, object]:
    """Replay script assertions against compact traces without executing side effects."""
    blockers = validate_workflow_script_static(script)
    assertion_results = [_evaluate_assertion(assertion, traces) for assertion in script.replay_assertions]
    node_results = [
        _evaluate_assertion(assertion, traces)
        for node in script.nodes
        for assertion in node.replay_assertions
    ]
    failed = [result for result in assertion_results + node_results if result["required"] and result["status"] != "passed"]
    return {
        "schema_version": "etchplan.workflow_script_replay.v1",
        "script_id": script.metadata.script_id,
        "status": "passed" if not blockers and not failed else "rejected",
        "traces_checked": len(traces),
        "static_blockers": blockers,
        "assertions": assertion_results,
        "node_assertions": node_results,
        "failed_required_assertions": failed,
    }


def _required_assertions_satisfied(assertions: list[WorkflowScriptReplayAssertion]) -> bool:
    """Return whether all required declared assertions have a passing-like status."""
    passing = {"passed", "available", "checked", "action_sequence_equivalent", "element_target_equivalent", "reward_equivalent_only"}
    return all(not assertion.required or assertion.status in passing for assertion in assertions)


def _schema_has_closed_enum(schema: dict[str, object]) -> bool:
    """Return whether a schema constrains at least one output field to finite enum values."""
    properties = schema.get("properties")
    if not isinstance(properties, dict):
        return False
    for value in properties.values():
        if isinstance(value, dict) and isinstance(value.get("enum"), list) and value["enum"]:
            return True
    return False


def _looks_like_open_ended_selector(node_id: str, name: str, schema: dict[str, object]) -> bool:
    """Return whether a partial-LLM node appears to generate tools, selectors, or plans."""
    text = f"{node_id} {name}".lower()
    open_ended_tokens = {"plan", "planner", "selector", "tool_choice", "tool_select", "generate_selector"}
    if any(token in text for token in open_ended_tokens):
        return True
    properties = schema.get("properties")
    if not isinstance(properties, dict):
        return False
    risky_fields = {"tool", "tool_name", "tool_call", "selector", "plan", "steps", "action"}
    return any(str(field).lower() in risky_fields for field in properties)


def _evaluate_assertion(assertion: WorkflowScriptReplayAssertion, traces: list[Trace]) -> dict[str, object]:
    """Evaluate one compact replay assertion against the provided trace sample."""
    if assertion.assertion_type in {"tool_sequence", "action_sequence"}:
        return _sequence_assertion_result(assertion, traces)
    if assertion.assertion_type == "state_equivalence":
        passed = any(trace.metadata.get("state_equivalence_checked") for trace in traces)
    elif assertion.assertion_type == "element_target":
        target_count = int(assertion.evidence.get("element_target_equivalent_count") or 0)
        required_support = int(assertion.evidence.get("support") or len(traces))
        passed = target_count >= min(required_support, len(traces)) if target_count else all(_trace_has_element_targets(trace) for trace in traces)
    elif assertion.assertion_type == "reward_outcome":
        passed = all(trace.metadata.get("reward_present") or "source_record_id" in trace.metadata for trace in traces) if traces else False
    elif assertion.assertion_type == "redaction":
        passed = all(not trace.metadata.get("raw_html_committed") and not trace.metadata.get("cleaned_html_committed") for trace in traces)
    else:
        passed = False
    return {
        "assertion_type": assertion.assertion_type,
        "status": "passed" if passed else "failed",
        "required": assertion.required,
        "declared_status": assertion.status,
        "evidence": assertion.evidence,
    }


def _sequence_assertion_result(assertion: WorkflowScriptReplayAssertion, traces: list[Trace]) -> dict[str, object]:
    """Evaluate required tool or browser-action sequence consistency."""
    expected = [str(value) for value in assertion.evidence.get("sequence", [])]
    observed = Counter(tuple(_trace_sequence(trace, assertion.assertion_type)) for trace in traces)
    matched = sum(count for sequence, count in observed.items() if _is_prefix(expected, list(sequence))) if expected else 0
    required_support = int(assertion.evidence.get("support") or len(traces))
    passed = bool(expected) and bool(traces) and matched >= min(required_support, len(traces))
    return {
        "assertion_type": assertion.assertion_type,
        "status": "passed" if passed else "failed",
        "required": assertion.required,
        "declared_status": assertion.status,
        "evidence": {**assertion.evidence, "matched_traces": matched, "required_support": required_support, "distinct_sequences": len(observed)},
    }


def _is_prefix(expected: list[str], observed: list[str]) -> bool:
    """Return whether the expected replay sequence is a stable observed prefix."""
    return len(observed) >= len(expected) and observed[: len(expected)] == expected


def _trace_sequence(trace: Trace, assertion_type: str) -> list[str]:
    """Return the compact tool or browser-action sequence for one trace."""
    if assertion_type == "tool_sequence":
        return [
            event.tool.name
            for event in trace.events
            if event.kind in {EventKind.TOOL_CALL, EventKind.API_REQUEST} and event.tool is not None
        ]
    return [event.name for event in trace.events if event.kind == EventKind.BROWSER_ACTION]


def _trace_has_element_targets(trace: Trace) -> bool:
    """Return whether all Mind2Web action events have positive target evidence."""
    action_events = [event for event in trace.events if event.kind == EventKind.BROWSER_ACTION]
    return bool(action_events) and all((event.output.redacted.get("positive_candidate_count") or 0) > 0 for event in action_events)
