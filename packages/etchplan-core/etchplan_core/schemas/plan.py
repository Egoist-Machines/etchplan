# SPDX-License-Identifier: Apache-2.0
"""ExecutionPlan IR schemas for compiler output and runtime interpretation."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any, Literal

from pydantic import Field, model_validator

from etchplan_core.schemas.common import EtchplanModel
from etchplan_core.schemas.policy import RuntimePolicy

LEGACY_MUTATING_TOOLS = {"billing.create_refund", "crm.add_note"}


class PlanMetadata(EtchplanModel):
    """Human-readable and immutable-version metadata for an ExecutionPlan."""

    plan_id: str
    plan_version_id: str
    name: str
    description: str
    owner: str = "support_automation"
    source_patterns: list[str]
    created_at: str
    approval_status: str = "draft"
    # Baseline counterfactual anchor: what the ORIGINAL agent cost/took for this
    # workflow, carried so the runtime can compute per-serve savings without a
    # live A/B. ``compile_pattern`` fills these from the mined pattern's recorded
    # averages (provenance "recorded"); hand-written plans may set them
    # "estimated"/"assumed". Left None when no baseline is known, the savings
    # engine then refuses to claim a dollar figure (basis "no_baseline").
    baseline_cost_usd: float | None = None
    baseline_latency_ms: float | None = None
    baseline_provenance: str = "unknown"  # recorded | estimated | assumed | unknown


class PlanSelector(EtchplanModel):
    """Workflow selector and confidence threshold for plan applicability."""

    workflow: str
    input_predicates: list[dict[str, Any]] = Field(default_factory=list)
    confidence_threshold: float = 0.8


class PlanBudget(EtchplanModel):
    """Runtime budget ceilings used by validation and execution."""

    max_cost_usd: float = 0.02
    max_latency_ms: int = 2500
    max_tool_calls: int = 8


class PlanNode(EtchplanModel):
    """One executable node in the typed ExecutionPlan graph subset."""

    id: str
    type: str
    tool: str | None = None
    function: str | None = None
    template: str | None = None
    mode: str | None = None
    mutability: str | None = None
    args: dict[str, Any] = Field(default_factory=dict)
    input: dict[str, Any] = Field(default_factory=dict)
    output: dict[str, Any] = Field(default_factory=dict)
    guards: list[dict[str, Any]] = Field(default_factory=list)
    policy: str | None = None
    on_fail: str | None = None
    # control.foreach: sub-nodes executed once per item of a resolved collection.
    # Bounded iteration is the one control-flow construct the IR allows; it is what
    # lets a compiled plan aggregate over / mutate a collection (the expressivity a
    # purely linear node list lacks) while staying inspectable and statically checkable.
    body: list[PlanNode] = Field(default_factory=list)

    def is_mutating_live(self) -> bool:
        """Return True when this node performs a live (non-dry-run) mutating call."""
        if self.type != "tool.call" or self.mode == "dry_run":
            return False
        if self.mutability is not None:
            return self.mutability != "read_only"
        return self.tool in LEGACY_MUTATING_TOOLS


def iter_nodes_preorder(nodes: list[PlanNode]) -> Iterator[PlanNode]:
    """Yield nodes in execution order, descending into ``control.foreach`` bodies.

    Mutation-safety and invariant checks must see loop-body nodes too (a mutating
    call hidden inside a foreach body still requires a gate + idempotency key), so
    every validator walks the plan through this pre-order flattening rather than
    the top-level node list alone.
    """
    for node in nodes:
        yield node
        if node.type == "control.foreach" and node.body:
            yield from iter_nodes_preorder(node.body)


class ExecutionPlan(EtchplanModel):
    """Versioned, inspectable compiler output consumed by validators and runtime."""

    # ``aec/v1alpha1`` is the legacy value (pre-rename); accepted so plans saved by older
    # builds still load. New plans are emitted as ``etchplan/v1alpha1``.
    apiVersion: Literal["etchplan/v1alpha1", "aec/v1alpha1"]
    kind: Literal["ExecutionPlan"]
    metadata: PlanMetadata
    selector: PlanSelector
    budget: PlanBudget
    inputs: dict[str, Any]
    state_requirements: dict[str, Any] = Field(default_factory=dict)
    nodes: list[PlanNode]
    outputs: dict[str, Any]
    fallbacks: dict[str, dict[str, Any]]
    runtime_policies: RuntimePolicy = Field(default_factory=RuntimePolicy)

    @model_validator(mode="after")
    def validate_mutation_nodes(self) -> ExecutionPlan:
        """Require gate and idempotency coverage for every live mutating node.

        Walks the plan in pre-order so a mutating call inside a ``control.foreach``
        body is held to the same gate + idempotency-key requirement as a top-level one.
        """
        all_nodes = list(iter_nodes_preorder(self.nodes))
        node_ids = {node.id for node in all_nodes}
        if "fallback_original_agent" not in self.fallbacks:
            raise ValueError("plans must include fallback_original_agent")
        for node in all_nodes:
            if node.is_mutating_live():
                if "idempotency_key" not in node.args:
                    raise ValueError(f"mutating node {node.id} must include idempotency_key")
                if "mutation_gate" not in node_ids:
                    raise ValueError("mutating plans must include a mutation_gate node")
        return self


# PlanNode references itself through ``body`` (control.foreach sub-nodes); finalize the
# forward reference now that the class is fully defined.
PlanNode.model_rebuild()
