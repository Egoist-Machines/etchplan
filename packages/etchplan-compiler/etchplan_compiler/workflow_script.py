# SPDX-License-Identifier: Apache-2.0
"""Builders and serializers for experimental benchmark workflow scripts."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml
from etchplan_core.ids import stable_id
from etchplan_core.schemas.pattern import Pattern
from etchplan_core.schemas.workflow_script import (
    WorkflowScript,
    WorkflowScriptGuard,
    WorkflowScriptLLMConfig,
    WorkflowScriptMetadata,
    WorkflowScriptNode,
    WorkflowScriptReplayAssertion,
    WorkflowScriptTypeRef,
)


def read_workflow_script(path: Path) -> WorkflowScript:
    """Read an experimental WorkflowScript from YAML or JSON."""
    payload = yaml.safe_load(path.read_text(encoding="utf-8")) if path.suffix in {".yaml", ".yml"} else json.loads(path.read_text(encoding="utf-8"))
    return WorkflowScript.model_validate(payload)


def write_workflow_script_json(script: WorkflowScript, path: Path) -> None:
    """Write an experimental WorkflowScript as formatted JSON."""
    path.write_text(json.dumps(script.model_dump(mode="json"), indent=2, sort_keys=True), encoding="utf-8")


def build_appworld_workflow_script(pattern: Pattern, oracle: dict[str, Any], blockers: list[str]) -> WorkflowScript:
    """Build an AppWorld script candidate with guarded mutations when evidence permits."""
    api_steps = [step for step in pattern.steps if step.event_kind == "api_request"]
    sequence = [step.name for step in api_steps]
    state_class = "guarded_mutation_state_diff" if pattern.mutating_steps else "readonly_task_world_state_equivalence"
    assertions = [
        WorkflowScriptReplayAssertion(
            assertion_type="tool_sequence",
            status="passed" if sequence else "missing",
            evidence={"sequence": sequence, "support": pattern.support},
        ),
        WorkflowScriptReplayAssertion(
            assertion_type="state_equivalence",
            status=str(oracle.get("state_equivalence") or "not_checked"),
            evidence={"oracle_type": oracle.get("oracle_type"), "traces_with_oracle": oracle.get("traces_with_oracle")},
        ),
    ]
    return WorkflowScript(
        schema_version="etchplan.workflow_script.v1",
        kind="WorkflowScript",
        metadata=_script_metadata("appworld", pattern, oracle, blockers, state_equivalence_class=state_class),
        inputs={
            "task_id": WorkflowScriptTypeRef(type="string", description="Redacted AppWorld task id or slot reference."),
            "idempotency_key": WorkflowScriptTypeRef(type="string", required=bool(pattern.mutating_steps), description="Required only for guarded mutating AppWorld APIs."),
        },
        outputs={"result": WorkflowScriptTypeRef(type="object", description="Compact AppWorld task/API result summary.")},
        nodes=[_appworld_script_node(index, step, assertions) for index, step in enumerate(api_steps, start=1)]
        + [
            WorkflowScriptNode(
                id="assert_state_equivalence",
                node_type="replay_assertion",
                name="appworld_state_equivalence_probe",
                replay_assertions=[assertions[1]],
                metadata={"native_status": oracle.get("status")},
            ),
            _fallback_node(),
        ],
        fallbacks=_fallbacks(),
        replay_assertions=assertions,
    )


def _appworld_script_node(index: int, step: Any, assertions: list[WorkflowScriptReplayAssertion]) -> WorkflowScriptNode:
    """Return one AppWorld workflow-script node with read-only or mutating guards."""
    if not step.is_mutating:
        return WorkflowScriptNode(
            id=f"lookup_{index}",
            node_type="cached_readonly_lookup",
            name=step.name,
            tool=step.name,
            inputs={"task_id": WorkflowScriptTypeRef(type="string")},
            outputs={"result": WorkflowScriptTypeRef(type="object")},
            cache={"scope": "benchmark_task_world", "key_fields": ["task_id", step.name]},
            replay_assertions=[],
            metadata={"position": step.position, "canonical_action": step.canonical_action},
        )
    return WorkflowScriptNode(
        id=f"mutate_{index}",
        node_type="deterministic_api_call",
        name=step.name,
        tool=step.name,
        mutability="idempotent_write",
        inputs={"task_id": WorkflowScriptTypeRef(type="string"), "idempotency_key": WorkflowScriptTypeRef(type="string"), "mutation_args": WorkflowScriptTypeRef(type="object")},
        outputs={"mutation_result": WorkflowScriptTypeRef(type="object")},
        guards=[
            WorkflowScriptGuard(expression="preconditions_proven == true", reason="AppWorld entity, state, context, and permission preconditions must be proven"),
            WorkflowScriptGuard(expression="idempotency_key != null", reason="AppWorld mutations require explicit idempotency evidence"),
            WorkflowScriptGuard(expression="state_diff_status == passed", reason="AppWorld mutations require expected-only state diffs and no collateral damage"),
        ],
        replay_assertions=assertions,
        metadata={"position": step.position, "canonical_action": step.canonical_action},
    )


def build_tau_decision_script(pattern: Pattern, oracle: dict[str, Any], blockers: list[str]) -> WorkflowScript:
    """Build a rejected tau non-refund script candidate carrying actual-tool evidence."""
    tool_steps = [step for step in pattern.steps if step.event_kind == "tool_call"]
    sequence = [step.name for step in tool_steps]
    assertions = [
        WorkflowScriptReplayAssertion(
            assertion_type="tool_sequence",
            status="passed" if sequence else "missing_actual_tool_sequence",
            evidence={"sequence": sequence, "support": pattern.support},
        ),
        WorkflowScriptReplayAssertion(
            assertion_type="reward_outcome",
            status=str(oracle.get("state_equivalence") or "recorded_reward_only"),
            evidence={"oracle_type": oracle.get("oracle_type"), "traces_with_oracle": oracle.get("traces_with_oracle")},
        ),
    ]
    return WorkflowScript(
        schema_version="etchplan.workflow_script.v1",
        kind="WorkflowScript",
        metadata=_script_metadata("tau_bench", pattern, oracle, blockers, state_equivalence_class="recorded_reward_only"),
        inputs={"request_features": WorkflowScriptTypeRef(type="object", description="Redacted customer/task features used for narrow classification.")},
        outputs={"adapter_decision": WorkflowScriptTypeRef(type="object", description="Rejected or validated adapter decision metadata.")},
        nodes=[
            _partial_llm_classifier_node(
                "classify_tau_non_refund_intent",
                labels=["return", "address_order_change", "unsupported_unknown"],
                redacted_fields=["workflow_hint", "event_names", "tool_names", "argument_keys"],
            )
        ]
        + [
            WorkflowScriptNode(
                id=f"tool_{index}",
                node_type="deterministic_tool_call",
                name=step.name,
                tool=step.name,
                mutability="reversible_write" if step.is_mutating else "read_only",
                inputs={"slots": WorkflowScriptTypeRef(type="object")},
                outputs={"tool_output": WorkflowScriptTypeRef(type="object")},
                guards=[WorkflowScriptGuard(expression="adapter_scope == selected_candidate", reason="only the selected non-refund adapter scope may execute")],
                replay_assertions=assertions if step.is_mutating else [],
                metadata={"position": step.position, "canonical_action": step.canonical_action},
            )
            for index, step in enumerate(tool_steps, start=1)
        ]
        + [_fallback_node()],
        fallbacks=_fallbacks(),
        replay_assertions=assertions,
    )


def build_mind2web_offline_script(pattern: Pattern, oracle: dict[str, Any], blockers: list[str]) -> WorkflowScript:
    """Build an offline-only Mind2Web browser-action script prototype from redacted features."""
    action_steps = [step for step in pattern.steps if step.event_kind == "browser_action"]
    sequence = [step.name for step in action_steps]
    element_target_count = int(oracle.get("element_target_equivalent_count") or 0)
    assertions = [
        WorkflowScriptReplayAssertion(
            assertion_type="action_sequence",
            status="action_sequence_equivalent" if sequence else "missing",
            evidence={"sequence": sequence, "support": pattern.support},
        ),
        WorkflowScriptReplayAssertion(
            assertion_type="element_target",
            status="element_target_equivalent" if element_target_count >= pattern.support else "partial_element_target_evidence",
            evidence={"element_target_equivalent_count": element_target_count, "support": pattern.support},
            required=False,
        ),
        WorkflowScriptReplayAssertion(
            assertion_type="redaction",
            status="passed",
            evidence={"raw_html_committed": False, "cleaned_html_committed": False},
        ),
    ]
    return WorkflowScript(
        schema_version="etchplan.workflow_script.v1",
        kind="WorkflowScript",
        metadata=_script_metadata("mind2web", pattern, oracle, blockers, state_equivalence_class="no_live_state_oracle"),
        inputs={"redacted_candidate_features": WorkflowScriptTypeRef(type="object", description="Redacted element, action, and value-type features only.")},
        outputs={"offline_action_plan": WorkflowScriptTypeRef(type="array", description="Offline browser-action skeleton; not live executable.")},
        nodes=[
            _partial_llm_classifier_node(
                "classify_element_target",
                labels=["target_equivalent", "target_ambiguous", "unsupported_unknown"],
                redacted_fields=["tag", "type", "role", "positive_candidate_count", "negative_candidate_count", "value_type"],
            )
        ]
        + [
            WorkflowScriptNode(
                id=f"browser_action_{index}",
                node_type="deterministic_tool_call",
                name=step.name,
                tool=step.name,
                mutability="external_side_effect",
                inputs={"target_features": WorkflowScriptTypeRef(type="object")},
                outputs={"offline_action": WorkflowScriptTypeRef(type="object")},
                guards=[WorkflowScriptGuard(expression="live_replay_oracle == true", reason="Mind2Web live execution requires credible reset/evaluation")],
                replay_assertions=assertions[:2],
                metadata={"offline_only": True, "position": step.position, "canonical_action": step.canonical_action},
            )
            for index, step in enumerate(action_steps, start=1)
        ]
        + [_fallback_node()],
        fallbacks=_fallbacks(),
        replay_assertions=assertions,
    )


def compact_workflow_script(script: WorkflowScript) -> dict[str, Any]:
    """Return small script metadata suitable for benchmark reports and docs."""
    partial_llm_nodes = [node for node in script.nodes if node.node_type == "partial_llm" and node.llm is not None]
    return {
        "schema_version": script.schema_version,
        "script_id": script.metadata.script_id,
        "script_version": script.metadata.script_version,
        "benchmark": script.metadata.benchmark,
        "workflow": script.metadata.workflow,
        "node_count": len(script.nodes),
        "node_types": [node.node_type for node in script.nodes],
        "partial_llm_nodes": [
            {
                "id": node.id,
                "model": node.llm.model if node.llm else None,
                "temperature": node.llm.temperature if node.llm else None,
                "redacted_input_fields": node.llm.redacted_input_fields if node.llm else [],
                "min_confidence": node.llm.min_confidence if node.llm else None,
                "provenance": node.llm.provenance if node.llm else {},
            }
            for node in partial_llm_nodes
        ],
        "replay_assertions": [assertion.model_dump(mode="json") for assertion in script.replay_assertions],
        "replay_oracle_class": script.metadata.replay_oracle_class,
        "state_equivalence_class": script.metadata.state_equivalence_class,
        "compile_safety_blockers": script.metadata.compile_safety_blockers,
    }


def _script_metadata(
    benchmark: str,
    pattern: Pattern,
    oracle: dict[str, Any],
    blockers: list[str],
    state_equivalence_class: str,
) -> WorkflowScriptMetadata:
    """Build shared script provenance metadata from benchmark evidence."""
    return WorkflowScriptMetadata(
        script_id=stable_id("script", {"benchmark": benchmark, "pattern_id": pattern.pattern_id, "workflow": pattern.workflow_hint}),
        name=f"{benchmark} {pattern.workflow_hint} workflow script",
        benchmark=benchmark,
        workflow=pattern.workflow_hint,
        script_version="etchplan.workflow_script.v0",
        source_pattern_ids=[pattern.pattern_id],
        clustering_provenance={
            "strategy": "semantic_cluster_then_actual_sequence",
            "support": pattern.support,
            "sequence_length": len(pattern.steps),
        },
        replay_oracle_class=str(oracle.get("oracle_type") or "missing"),
        state_equivalence_class=state_equivalence_class,
        compile_safety_blockers=blockers,
        created_at=datetime.now(UTC).isoformat(),
    )


def _partial_llm_classifier_node(node_id: str, labels: list[str], redacted_fields: list[str]) -> WorkflowScriptNode:
    """Create a schema-constrained partial-LLM classification node over redacted features."""
    return WorkflowScriptNode(
        id=node_id,
        node_type="partial_llm",
        name=node_id,
        inputs={"features": WorkflowScriptTypeRef(type="object")},
        outputs={"classification": WorkflowScriptTypeRef(type="object")},
        llm=WorkflowScriptLLMConfig(
            provider="openai",
            model="gpt-4o-mini",
            temperature=0.0,
            output_schema={
                "type": "object",
                "properties": {
                    "label": {"type": "string", "enum": labels},
                    "confidence": {"type": "number", "minimum": 0.0, "maximum": 1.0},
                    "reason": {"type": "string", "maxLength": 240},
                },
                "required": ["label", "confidence", "reason"],
                "additionalProperties": False,
            },
            redacted_input_fields=redacted_fields,
            min_confidence=0.8,
            provenance={"purpose": "classification_only", "raw_payload_persistence": False},
        ),
    )


def _fallback_node() -> WorkflowScriptNode:
    """Return the standard fallback node for script candidates."""
    return WorkflowScriptNode(id="fallback_original_agent", node_type="fallback", name="fallback_original_agent", fallback=None)


def _fallbacks() -> dict[str, dict[str, Any]]:
    """Return the standard script fallback registry."""
    return {"fallback_original_agent": {"type": "original_agent", "reason": "script guard or replay assertion failed"}}
