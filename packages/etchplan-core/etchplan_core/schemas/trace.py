# SPDX-License-Identifier: Apache-2.0
"""Canonical trace, event, artifact, and tool schema models."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import Field, field_validator, model_validator

from etchplan_core.schemas.common import Cost, EtchplanModel, EventKind, Mutability, RedactedPayload, Status, utc_now


class ToolSchema(EtchplanModel):
    """Describes a callable tool including mutability and idempotency behavior.

    ``preconditions``/``postconditions`` are author-declared abstract state
    facts (e.g. "order_loaded") enabling compositional plan verification;
    absent declarations impose no constraint.
    """

    name: str
    version: str = "local"
    namespace: str = "default"
    input_schema: dict[str, Any] = Field(default_factory=dict)
    output_schema: dict[str, Any] = Field(default_factory=dict)
    mutability: Mutability = Mutability.READ_ONLY
    idempotency_supported: bool = False
    dry_run_supported: bool = False
    undo_supported: bool = False
    preconditions: list[str] = Field(default_factory=list)
    postconditions: list[str] = Field(default_factory=list)


class EventRisk(EtchplanModel):
    """Captures runtime risk metadata used by validators and mutation gates."""

    level: str = "low"
    requires_approval: bool = False
    external_side_effect: bool = False
    pii_touched: bool = False


class EventCompiler(EtchplanModel):
    """Stores compiler-specific annotations added during normalization and mining."""

    canonical_action: str | None = None
    slot_values: dict[str, str] = Field(default_factory=dict)
    fingerprint: str | None = None
    is_mutating: bool = False


class Event(EtchplanModel):
    """Represents one normalized trace step with redacted payloads and risk metadata."""

    event_id: str
    trace_id: str
    event_index: int = Field(ge=0)
    timestamp: datetime = Field(default_factory=utc_now)
    kind: EventKind
    actor: str = "agent"
    name: str
    status: Status = Status.SUCCESS
    parent_event_id: str | None = None
    input: RedactedPayload = Field(default_factory=RedactedPayload)
    output: RedactedPayload = Field(default_factory=RedactedPayload)
    cost: Cost = Field(default_factory=Cost)
    tool: ToolSchema | None = None
    risk: EventRisk = Field(default_factory=EventRisk)
    compiler: EventCompiler = Field(default_factory=EventCompiler)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_mutating_metadata(self) -> Event:
        """Mark mutating tool calls and escalate risk when idempotency is unsupported.

        Ingestion must accept real-world traces whose mutating tools lack
        idempotency support (shell commands, file edits); the hard requirement
        is enforced where it matters, at compile time, where such steps are
        synthesis errors and compile-safety blockers.
        """
        mutating = self.tool is not None and self.tool.mutability != Mutability.READ_ONLY
        if mutating:
            self.compiler.is_mutating = True
            if not self.tool.idempotency_supported:
                self.risk.level = "high"
                self.risk.requires_approval = True
        return self


class Outcome(EtchplanModel):
    """Normalized end-state label for replay and mining success-rate calculations."""

    label: str = "unknown"
    score: float = Field(default=0.0, ge=0.0, le=1.0)
    human_escalated: bool = False


class Artifact(EtchplanModel):
    """Metadata for large payloads stored outside inline trace rows."""

    artifact_id: str
    trace_id: str
    event_id: str | None = None
    kind: str
    uri: str
    sha256: str
    content_type: str = "application/octet-stream"
    redaction_status: str = "redacted"
    created_at: datetime = Field(default_factory=utc_now)
    metadata: dict[str, Any] = Field(default_factory=dict)


class Trace(EtchplanModel):
    """Represents one complete agent execution episode and its normalized events."""

    trace_id: str
    tenant_id: str = "tenant_demo"
    app_id: str = "support_agent"
    workflow_hint: str = "unknown"
    started_at: datetime
    ended_at: datetime
    status: Status
    outcome: Outcome = Field(default_factory=Outcome)
    cost: Cost = Field(default_factory=Cost)
    events: list[Event] = Field(default_factory=list)
    artifacts: list[Artifact] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("events")
    @classmethod
    def validate_event_order(cls, events: list[Event]) -> list[Event]:
        """Reject duplicate event indexes and non-monotonic event ordering."""
        indexes = [event.event_index for event in events]
        if len(indexes) != len(set(indexes)):
            raise ValueError("trace events contain duplicate event_index values")
        if indexes != sorted(indexes):
            raise ValueError("trace events must be sorted by event_index")
        return events

    @model_validator(mode="after")
    def validate_event_trace_ids(self) -> Trace:
        """Ensure all child events and artifacts belong to the enclosing trace."""
        for event in self.events:
            if event.trace_id != self.trace_id:
                raise ValueError(f"event {event.event_id} belongs to another trace")
        for artifact in self.artifacts:
            if artifact.trace_id != self.trace_id:
                raise ValueError(f"artifact {artifact.artifact_id} belongs to another trace")
        if self.ended_at < self.started_at:
            raise ValueError("ended_at must be greater than or equal to started_at")
        return self
