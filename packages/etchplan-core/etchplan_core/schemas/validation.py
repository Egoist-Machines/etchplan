# SPDX-License-Identifier: Apache-2.0
"""Validation report schemas for static checks, estimated replay, and executed replay."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import Field

from etchplan_core.schemas.common import EtchplanModel, Status, utc_now

MetricProvenance = Literal["measured", "recorded", "estimated", "assumed"]

MeasurementMode = Literal["executed_sandbox_replay", "estimator_v0_assumed", "static_only"]


class ValidationMetric(EtchplanModel):
    """Named numeric metric in a validation run with explicit provenance.

    Provenance meanings:
    - measured: observed by actually executing the compiled plan.
    - recorded: taken from ingested baseline traces.
    - estimated: derived arithmetically from recorded values.
    - assumed: produced from fixed constants, not from any observation.
    """

    name: str
    value: float
    provenance: MetricProvenance = "estimated"


class ValidationRun(EtchplanModel):
    """Captures replay outcomes, safety checks, and efficiency deltas for a plan.

    ``measurement_mode`` states how the compiled-side numbers were produced.
    Deltas from an ``estimator_v0_assumed`` run must not be reported as findings.
    """

    validation_id: str
    plan_id: str
    status: Status
    measurement_mode: MeasurementMode = "estimator_v0_assumed"
    created_at: str = Field(default_factory=lambda: utc_now().isoformat())
    traces_evaluated: int = 0
    success_delta: float = 0.0
    cost_delta: float = 0.0
    latency_delta: float = 0.0
    tool_call_delta: float = 0.0
    llm_call_delta: float = 0.0
    fallback_rate: float = 0.0
    duplicate_writes: int = 0
    forbidden_diffs: int = 0
    safety_violations: list[str] = Field(default_factory=list)
    metrics: list[ValidationMetric] = Field(default_factory=list)
    details: dict[str, Any] = Field(default_factory=dict)
