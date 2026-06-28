# SPDX-License-Identifier: Apache-2.0
"""Benchmark-native event-log abstraction and compile-gate evidence."""

from __future__ import annotations

from collections import Counter, defaultdict
from typing import Any

from etchplan_core.hashing import sha256_json
from etchplan_core.schemas.common import EventKind, Mutability
from etchplan_core.schemas.pattern import Pattern
from etchplan_core.schemas.trace import Event, Trace
from etchplan_miner.fingerprints import argument_shape

COMPILE_BLOCKER_LABELS = {
    "unstable_skeleton",
    "mutating_without_idempotency",
    "benchmark_oracle_ambiguous",
    "missing_reset_oracle",
    "selector_instability",
    "llm_abstained",
    "out_of_bounds_risk",
    "insufficient_support",
}

EXECUTABLE_KINDS = {
    EventKind.TOOL_CALL,
    EventKind.API_REQUEST,
    EventKind.BROWSER_ACTION,
    EventKind.DESKTOP_ACTION,
    EventKind.TERMINAL_COMMAND,
    EventKind.FILE_WRITE,
    EventKind.DB_MUTATION,
}

SCAFFOLDING_KINDS = {
    EventKind.USER_MESSAGE,
    EventKind.AGENT_MESSAGE,
    EventKind.SYSTEM_MESSAGE,
    EventKind.LLM_CALL_START,
    EventKind.LLM_CALL_END,
}


def compile_blocker(label: str, message: str, evidence: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return one stable compile-safety blocker with a machine-readable label."""
    if label not in COMPILE_BLOCKER_LABELS:
        raise ValueError(f"unsupported compile blocker label: {label}")
    return {"label": label, "message": message, "evidence": evidence or {}}


def blocker_messages(blockers: list[dict[str, Any]]) -> list[str]:
    """Render labeled blockers as backward-compatible human-readable reason strings."""
    return [f"{blocker['label']}: {blocker['message']}" for blocker in blockers]


def benchmark_event_log(
    benchmark: str,
    traces: list[Trace],
    pattern: Pattern | None = None,
) -> dict[str, Any]:
    """Build compact benchmark-native event evidence for compile-gate decisions."""
    trace_logs = [_trace_event_log(benchmark, trace) for trace in traces]
    executable_sequences = Counter(tuple(row["executable_skeleton"]) for row in trace_logs)
    dominant_sequence, dominant_support = _dominant_sequence(executable_sequences)
    pattern_sequence = executable_pattern_sequence(pattern)
    return {
        "schema_version": "etchplan.benchmark_event_log.v1",
        "benchmark": benchmark,
        "trace_count": len(traces),
        "event_counts": dict(sorted(_event_type_counts(trace_logs).items())),
        "sample": trace_logs[:5],
        "dominant_executable_skeleton": list(dominant_sequence),
        "dominant_skeleton_support": dominant_support,
        "dominant_skeleton_agreement": _ratio(dominant_support, len(traces)),
        "pattern_executable_skeleton": pattern_sequence,
        "pattern_skeleton_support": _sequence_support(pattern_sequence, trace_logs),
        "pattern_skeleton_agreement": _ratio(_sequence_support(pattern_sequence, trace_logs), len(traces)),
        "sequence_conformance": _sequence_conformance(pattern_sequence, trace_logs),
        "argument_schema_stability": _argument_schema_stability(trace_logs, pattern_sequence),
        "benchmark_outcome_agreement": _benchmark_outcome_agreement(benchmark, traces),
        "adapter_boundaries": adapter_boundary_evidence(benchmark, traces),
    }


def executable_pattern_sequence(pattern: Pattern | None) -> list[str]:
    """Return the executable portion of a mined pattern skeleton."""
    if pattern is None:
        return []
    return [
        step.name
        for step in pattern.steps
        if _event_kind_from_value(step.event_kind) in EXECUTABLE_KINDS
    ]


def event_log_compile_blockers(
    benchmark: str,
    event_log: dict[str, Any],
    min_compile_support: int,
) -> list[dict[str, Any]]:
    """Return compile blockers derived from skeleton, schema, oracle, and boundary gates."""
    blockers: list[dict[str, Any]] = []
    pattern_sequence = list(event_log.get("pattern_executable_skeleton") or [])
    support = int(event_log.get("pattern_skeleton_support") or 0)
    conformance = event_log.get("sequence_conformance") or {}
    schema = event_log.get("argument_schema_stability") or {}
    outcome = event_log.get("benchmark_outcome_agreement") or {}
    boundaries = event_log.get("adapter_boundaries") or {}
    if not pattern_sequence:
        blockers.append(
            compile_blocker(
                "unstable_skeleton",
                "candidate has no benchmark-native executable backbone after conversational scaffolding is removed",
                {"pattern_executable_skeleton": pattern_sequence},
            )
        )
    elif support < min_compile_support:
        blockers.append(
            compile_blocker(
                "unstable_skeleton",
                f"executable skeleton support {support} is below compile threshold {min_compile_support}",
                {"pattern_skeleton_support": support, "support_threshold": min_compile_support},
            )
        )
    if float(conformance.get("prefix_conformance", 0.0)) < 0.8:
        blockers.append(
            compile_blocker(
                "unstable_skeleton",
                "pattern executable skeleton does not conform across enough cluster traces",
                conformance,
            )
        )
    if schema.get("status") != "stable":
        blockers.append(
            compile_blocker(
                "selector_instability",
                "argument schema shapes vary for executable actions in the candidate cluster",
                schema,
            )
        )
    if outcome.get("status") not in {"agreed", "offline_action_agreed"}:
        blockers.append(
            compile_blocker(
                "benchmark_oracle_ambiguous",
                "benchmark-native outcome evidence is missing or inconsistent for the candidate cluster",
                outcome,
            )
        )
    if benchmark in {"workarena", "fieldworkarena", "mind2web"} and not boundaries.get("reset_oracle_available"):
        blockers.append(
            compile_blocker(
                "missing_reset_oracle",
                f"{benchmark} lacks a proven reset/evaluation oracle for live workflow replay",
                boundaries,
            )
        )
    return blockers


def adapter_boundary_evidence(benchmark: str, traces: list[Trace]) -> dict[str, Any]:
    """Report benchmark adapter-boundary readiness without storing raw observations or media."""
    if benchmark == "workarena":
        validated = sum(1 for trace in traces if trace.metadata.get("browser_replay_status") == "validated")
        replayed = sum(1 for trace in traces if trace.metadata.get("browser_replay_status") not in {None, "registry_only"})
        reset_successes = sum(1 for trace in traces for event in trace.events if event.name == "browsergym_reset")
        dry_runs = sum(1 for trace in traces for event in trace.events if event.name == "browsergym_dry_run_noop")
        native_validations = sum(1 for trace in traces for event in trace.events if event.name == "browsergym_native_validate")
        return {
            "benchmark": benchmark,
            "observation_normalization": "compact_browsergym_metadata",
            "candidate_generation": "registry_or_atomic_task_ids",
            "action_execution": "browsergym_action_or_dry_run_noop",
            "reset_oracle_available": validated > 0,
            "gated_dataset_access": "available" if replayed else "not_exercised_or_blocked",
            "browser_reset_success_count": reset_successes,
            "dry_run_noop_count": dry_runs,
            "native_validate_count": native_validations,
            "oracle_check": "browsergym_native_validate" if native_validations else "blocked_missing_gated_servicenow_instance",
            "validated_trace_count": validated,
            "media_committed": False,
        }
    if benchmark == "fieldworkarena":
        return {
            "benchmark": benchmark,
            "observation_normalization": "pending_compact_multimodal_metadata",
            "candidate_generation": "blocked_until_gated_dataset_access",
            "action_execution": "blocked_until_servicenow_and_media_data_available",
            "reset_oracle_available": False,
            "oracle_check": "blocked_gated_access",
            "media_committed": False,
        }
    if benchmark == "mind2web":
        return {
            "benchmark": benchmark,
            "observation_normalization": "redacted_action_element_fingerprints",
            "candidate_generation": "offline_positive_negative_candidate_metadata",
            "action_execution": "offline_only_not_live_replay",
            "reset_oracle_available": False,
            "oracle_check": "offline_element_operation_step_task_metrics",
            "media_committed": False,
        }
    if benchmark == "appworld":
        checked = sum(1 for trace in traces if trace.metadata.get("state_equivalence_checked"))
        mutating = sum(
            1
            for trace in traces
            for event in trace.events
            if event.tool is not None and event.tool.namespace == "appworld" and event.tool.mutability != Mutability.READ_ONLY
        )
        return {
            "benchmark": benchmark,
            "observation_normalization": "task_world_api_metadata",
            "candidate_generation": "api_family_domain_and_mutation_family_clusters",
            "action_execution": "read_only_or_guarded_mutating_task_world_api_calls",
            "reset_oracle_available": checked > 0,
            "oracle_check": "database_state_equivalence_and_compact_state_diff_assertions",
            "state_equivalence_trace_count": checked,
            "mutating_event_count": mutating,
            "media_committed": False,
        }
    return {
        "benchmark": benchmark,
        "observation_normalization": "tool_call_metadata",
        "candidate_generation": "semantic_cluster_actual_tool_sequences",
        "action_execution": "recorded_tool_call_replay",
        "reset_oracle_available": False,
        "oracle_check": "recorded_reward_or_state_equivalence",
        "media_committed": False,
    }


def _trace_event_log(benchmark: str, trace: Trace) -> dict[str, Any]:
    """Return a compact per-trace event log split into backbone and scaffold evidence."""
    executable = [_event_summary(event, "executable_backbone") for event in trace.events if is_executable_event(event)]
    binding_scaffold = [
        _event_summary(event, "binding_scaffold")
        for event in trace.events
        if is_binding_scaffold_event(benchmark, event)
    ]
    auxiliary_scaffold = [
        _event_summary(event, "auxiliary_scaffold")
        for event in trace.events
        if event.kind in SCAFFOLDING_KINDS and not is_binding_scaffold_event(benchmark, event)
    ]
    outcomes = [
        _event_summary(event, "benchmark_outcome")
        for event in trace.events
        if event.kind in {EventKind.TOOL_RESULT, EventKind.API_RESPONSE, EventKind.VALIDATION_CHECK}
    ]
    return {
        "trace_id": trace.trace_id,
        "workflow_hint": trace.workflow_hint,
        "outcome": {"label": trace.outcome.label, "score": trace.outcome.score, "status": trace.status.value},
        "executable_skeleton": [event["name"] for event in executable],
        "executable": executable,
        "binding_scaffold": binding_scaffold,
        "auxiliary_scaffold_count": len(auxiliary_scaffold),
        "benchmark_outcomes": outcomes,
    }


def is_executable_event(event: Event) -> bool:
    """Return whether an event belongs to the deterministic executable backbone."""
    return event.kind in EXECUTABLE_KINDS


def is_binding_scaffold_event(benchmark: str, event: Event) -> bool:
    """Return whether a conversational event carries slot, policy, or choice evidence."""
    if event.kind == EventKind.USER_MESSAGE:
        return True
    if benchmark == "tau_bench" and event.kind == EventKind.LLM_CALL_END:
        tool_call_count = event.output.redacted.get("tool_call_count", 0)
        return isinstance(tool_call_count, int | float) and tool_call_count > 0
    return bool(event.metadata.get("binds_slots") or event.metadata.get("policy_relevant") or event.metadata.get("justifies_choice"))


def _event_summary(event: Event, role: str) -> dict[str, Any]:
    """Summarize one event using hashes, argument keys, and mutability metadata only."""
    input_shape = argument_shape(event.input.redacted)
    output_shape = argument_shape(event.output.redacted)
    return {
        "role": role,
        "index": event.event_index,
        "kind": event.kind.value,
        "name": event.tool.name if event.tool is not None else event.name,
        "mutability": event.tool.mutability.value if event.tool is not None else Mutability.READ_ONLY.value,
        "input_keys": sorted(input_shape),
        "input_shape_hash": sha256_json(input_shape)[:12],
        "output_keys": sorted(output_shape),
        "output_shape_hash": sha256_json(output_shape)[:12],
    }


def _event_type_counts(trace_logs: list[dict[str, Any]]) -> Counter[str]:
    """Count compact event-log roles across all trace logs."""
    counts: Counter[str] = Counter()
    for trace_log in trace_logs:
        counts["executable_backbone"] += len(trace_log["executable"])
        counts["binding_scaffold"] += len(trace_log["binding_scaffold"])
        counts["auxiliary_scaffold"] += int(trace_log["auxiliary_scaffold_count"])
        counts["benchmark_outcome"] += len(trace_log["benchmark_outcomes"])
    return counts


def _dominant_sequence(sequences: Counter[tuple[str, ...]]) -> tuple[tuple[str, ...], int]:
    """Return the most common executable skeleton and its support."""
    if not sequences:
        return (), 0
    sequence, support = sequences.most_common(1)[0]
    return sequence, support


def _sequence_support(sequence: list[str], trace_logs: list[dict[str, Any]]) -> int:
    """Count traces whose executable skeleton starts with the candidate sequence."""
    if not sequence:
        return 0
    return sum(1 for trace_log in trace_logs if _is_prefix(sequence, trace_log["executable_skeleton"]))


def _sequence_conformance(sequence: list[str], trace_logs: list[dict[str, Any]]) -> dict[str, Any]:
    """Measure prefix conformance and simple sequence-distance evidence."""
    if not trace_logs or not sequence:
        return {"prefix_conformance": 0.0, "mean_normalized_edit_distance": 1.0, "traces_checked": len(trace_logs)}
    distances = [_normalized_edit_distance(sequence, trace_log["executable_skeleton"]) for trace_log in trace_logs]
    support = _sequence_support(sequence, trace_logs)
    return {
        "prefix_conformance": _ratio(support, len(trace_logs)),
        "mean_normalized_edit_distance": round(sum(distances) / len(distances), 4),
        "traces_checked": len(trace_logs),
        "conforming_trace_count": support,
    }


def _argument_schema_stability(trace_logs: list[dict[str, Any]], sequence: list[str]) -> dict[str, Any]:
    """Return whether executable argument schemas are stable for the candidate sequence."""
    shapes_by_action: dict[str, set[tuple[str, ...]]] = defaultdict(set)
    hashes_by_action: dict[str, set[str]] = defaultdict(set)
    for trace_log in trace_logs:
        events = trace_log["executable"]
        for expected_name in sequence:
            match = next((event for event in events if event["name"] == expected_name), None)
            if match is None:
                continue
            shapes_by_action[expected_name].add(tuple(match["input_keys"]))
            hashes_by_action[expected_name].add(str(match["input_shape_hash"]))
    unstable = {
        action: sorted(list(shapes))[:4]
        for action, shapes in shapes_by_action.items()
        if len(shapes) > 1 or len(hashes_by_action[action]) > 1
    }
    missing = [action for action in sequence if action not in shapes_by_action]
    return {
        "status": "stable" if not unstable and not missing else "unstable",
        "actions_checked": sorted(shapes_by_action),
        "unstable_actions": unstable,
        "missing_actions": missing,
    }


def _benchmark_outcome_agreement(benchmark: str, traces: list[Trace]) -> dict[str, Any]:
    """Summarize whether benchmark-native outcomes agree across the candidate traces."""
    if not traces:
        return {"status": "missing", "traces_checked": 0}
    labels = Counter(trace.outcome.label for trace in traces)
    successes = sum(1 for trace in traces if trace.outcome.score >= 0.9 and trace.status.value == "success")
    if benchmark == "mind2web":
        offline = all(trace.metadata.get("action_sequence") for trace in traces)
        return {
            "status": "offline_action_agreed" if offline else "missing",
            "labels": dict(sorted(labels.items())),
            "success_like_trace_count": successes,
            "traces_checked": len(traces),
        }
    return {
        "status": "agreed" if len(labels) == 1 and successes == len(traces) else "ambiguous",
        "labels": dict(sorted(labels.items())),
        "success_like_trace_count": successes,
        "traces_checked": len(traces),
    }


def _normalized_edit_distance(left: list[str], right: list[str]) -> float:
    """Return normalized Levenshtein distance between two action-name sequences."""
    if not left and not right:
        return 0.0
    previous = list(range(len(right) + 1))
    for left_index, left_value in enumerate(left, start=1):
        current = [left_index]
        for right_index, right_value in enumerate(right, start=1):
            substitution = previous[right_index - 1] + (0 if left_value == right_value else 1)
            current.append(min(previous[right_index] + 1, current[-1] + 1, substitution))
        previous = current
    return round(previous[-1] / max(len(left), len(right), 1), 4)


def _is_prefix(expected: list[str], observed: list[str]) -> bool:
    """Return whether expected is a prefix of the observed sequence."""
    return len(observed) >= len(expected) and observed[: len(expected)] == expected


def _event_kind_from_value(value: str) -> EventKind | None:
    """Parse an EventKind value from mined pattern metadata."""
    try:
        return EventKind(value)
    except ValueError:
        return None


def _ratio(numerator: int, denominator: int) -> float:
    """Return a rounded ratio while handling empty denominators."""
    if denominator <= 0:
        return 0.0
    return round(numerator / denominator, 4)
