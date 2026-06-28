# SPDX-License-Identifier: Apache-2.0
"""Experimental workflow-script IR for trace-derived semi-deterministic programs."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import Field, model_validator

from etchplan_core.schemas.common import EtchplanModel


class WorkflowScriptTypeRef(EtchplanModel):
    """Describes the shape of one workflow-script input, output, or node value."""

    type: Literal["string", "integer", "number", "boolean", "object", "array", "null"]
    required: bool = True
    description: str | None = None
    json_schema: dict[str, Any] = Field(default_factory=dict)


class WorkflowScriptGuard(EtchplanModel):
    """Declares a precondition that must hold before a script node can run."""

    expression: str
    on_fail: str = "fallback_original_agent"
    reason: str


class WorkflowScriptLLMConfig(EtchplanModel):
    """Records the fixed, schema-constrained partial LLM settings for one node."""

    provider: Literal["openai"]
    model: str
    temperature: float = 0.0
    response_format: Literal["json_schema"] = "json_schema"
    output_schema: dict[str, Any]
    redacted_input_fields: list[str]
    confidence_field: str = "confidence"
    reason_field: str = "reason"
    min_confidence: float = Field(default=0.8, ge=0.0, le=1.0)
    fallback_on_schema_error: str = "fallback_original_agent"
    provenance: dict[str, Any] = Field(default_factory=dict)


class WorkflowScriptReplayAssertion(EtchplanModel):
    """Captures benchmark-native replay evidence required for script compilation."""

    assertion_type: Literal["action_sequence", "tool_sequence", "state_equivalence", "element_target", "reward_outcome", "redaction"]
    status: str
    evidence: dict[str, Any] = Field(default_factory=dict)
    required: bool = True


class WorkflowScriptNode(EtchplanModel):
    """Represents one deterministic, lookup, fallback, assertion, or partial-LLM node."""

    id: str
    node_type: Literal[
        "deterministic_tool_call",
        "deterministic_api_call",
        "cached_readonly_lookup",
        "guard",
        "fallback",
        "replay_assertion",
        "partial_llm",
    ]
    name: str
    inputs: dict[str, WorkflowScriptTypeRef] = Field(default_factory=dict)
    outputs: dict[str, WorkflowScriptTypeRef] = Field(default_factory=dict)
    tool: str | None = None
    mutability: Literal["read_only", "idempotent_write", "reversible_write", "external_side_effect", "irreversible_or_high_risk"] = "read_only"
    cache: dict[str, Any] = Field(default_factory=dict)
    guards: list[WorkflowScriptGuard] = Field(default_factory=list)
    fallback: str | None = "fallback_original_agent"
    replay_assertions: list[WorkflowScriptReplayAssertion] = Field(default_factory=list)
    llm: WorkflowScriptLLMConfig | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_node_contract(self) -> WorkflowScriptNode:
        """Ensure node-specific fields match the declared workflow-script node type."""
        if self.node_type in {"deterministic_tool_call", "deterministic_api_call", "cached_readonly_lookup"} and not self.tool:
            raise ValueError(f"{self.node_type} node {self.id!r} requires a tool")
        if self.node_type == "cached_readonly_lookup" and self.mutability != "read_only":
            raise ValueError(f"cached lookup node {self.id!r} must be read-only")
        if self.node_type == "partial_llm" and self.llm is None:
            raise ValueError(f"partial LLM node {self.id!r} requires fixed LLM config")
        if self.node_type != "partial_llm" and self.llm is not None:
            raise ValueError(f"non-LLM node {self.id!r} cannot include LLM config")
        if self.node_type == "fallback" and self.mutability != "read_only":
            raise ValueError(f"fallback node {self.id!r} cannot be mutating")
        return self


class WorkflowScriptMetadata(EtchplanModel):
    """Stores provenance for one experimental workflow-script artifact."""

    script_id: str
    name: str
    benchmark: str
    workflow: str
    script_version: Literal["etchplan.workflow_script.v0", "aec.workflow_script.v0"]
    source_plan_id: str | None = None
    source_pattern_ids: list[str] = Field(default_factory=list)
    semantic_grouping_strategy: str = "heuristic_or_schema_constrained_label"
    clustering_provenance: dict[str, Any] = Field(default_factory=dict)
    replay_oracle_class: str
    state_equivalence_class: str
    compile_safety_blockers: list[str] = Field(default_factory=list)
    created_at: str


class WorkflowScript(EtchplanModel):
    """Versioned experimental program layer that remains separate from ExecutionPlan."""

    schema_version: Literal["etchplan.workflow_script.v1", "aec.workflow_script.v1"]
    kind: Literal["WorkflowScript"]
    metadata: WorkflowScriptMetadata
    inputs: dict[str, WorkflowScriptTypeRef] = Field(default_factory=dict)
    outputs: dict[str, WorkflowScriptTypeRef] = Field(default_factory=dict)
    nodes: list[WorkflowScriptNode]
    fallbacks: dict[str, dict[str, Any]]
    replay_assertions: list[WorkflowScriptReplayAssertion] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_script_contract(self) -> WorkflowScript:
        """Require fallback and replay coverage for benchmark-derived scripts."""
        node_ids = {node.id for node in self.nodes}
        if "fallback_original_agent" not in self.fallbacks:
            raise ValueError("workflow scripts must include fallback_original_agent")
        for node in self.nodes:
            if node.fallback is not None and node.fallback not in self.fallbacks and node.fallback not in node_ids:
                raise ValueError(f"node {node.id!r} references unknown fallback {node.fallback!r}")
        if not self.replay_assertions and not any(node.replay_assertions for node in self.nodes):
            raise ValueError("workflow scripts must include benchmark replay assertions")
        return self
