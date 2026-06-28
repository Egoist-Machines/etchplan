# SPDX-License-Identifier: Apache-2.0
"""Pattern schema emitted by frequent workflow mining."""

from __future__ import annotations

from typing import Any

from pydantic import Field

from etchplan_core.schemas.common import EtchplanModel


class PatternStep(EtchplanModel):
    """Describes one canonical action within a mined repeated workflow.

    ``args_template`` is the exemplar redacted/slotted argument payload.
    ``arg_bindings`` maps argument keys to their observed data-flow source:
    ``const:<json>`` (same literal in every supporting trace),
    ``input:<slot_name>`` (value first appears in the user request or as an
    ambient run input), or ``flow:<step_name>.<output_path>`` (value first
    produced by an earlier step's output).
    """

    position: int
    fingerprint: str
    event_kind: str
    name: str
    canonical_action: str
    is_mutating: bool = False
    mutability: str | None = None
    mode: str | None = None
    idempotency_supported: bool = False
    args_template: dict[str, Any] = Field(default_factory=dict)
    arg_bindings: dict[str, str] = Field(default_factory=dict)


class Pattern(EtchplanModel):
    """Represents a high-support sequence with opportunity metrics for compilation."""

    pattern_id: str
    workflow_hint: str
    steps: list[PatternStep]
    support: int
    trace_ids: list[str]
    success_rate: float
    avg_cost_usd: float
    avg_latency_ms: float
    avg_tool_calls: float
    avg_llm_calls: float
    mutating_steps: list[str] = Field(default_factory=list)
    branch_hints: list[str] = Field(default_factory=list)
    opportunity_score: float = 0.0
    metadata: dict[str, Any] = Field(default_factory=dict)
