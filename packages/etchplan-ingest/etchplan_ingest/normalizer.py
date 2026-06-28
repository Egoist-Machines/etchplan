# SPDX-License-Identifier: Apache-2.0
"""Normalization helpers for converting raw JSON objects into canonical traces."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from etchplan_core.hashing import sha256_json
from etchplan_core.ids import stable_id
from etchplan_core.schemas.common import Cost, EventKind, Mutability, RedactedPayload, Status
from etchplan_core.schemas.trace import Event, EventCompiler, EventRisk, Outcome, ToolSchema, Trace

from etchplan_ingest.redaction import redact_payload
from etchplan_ingest.slotter import Slotter


def parse_time(value: str | None) -> datetime:
    """Parse an ISO timestamp or return the current UTC time for missing values."""
    if value is None:
        return datetime.now(UTC)
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def normalize_trace(raw: dict[str, Any], source: str = "jsonl") -> Trace:
    """Normalize one raw trace mapping into a validated canonical Trace."""
    slotter = Slotter()
    trace_id = raw.get("trace_id") or stable_id("tr", raw)
    raw_events = raw.get("events", [])
    events = [
        normalize_event(event_raw, trace_id, index, slotter)
        for index, event_raw in enumerate(raw_events)
    ]
    total_cost = Cost(
        usd=sum(event.cost.usd for event in events),
        latency_ms=sum(event.cost.latency_ms for event in events),
        input_tokens=sum(event.cost.input_tokens for event in events),
        output_tokens=sum(event.cost.output_tokens for event in events),
        tool_calls=sum(1 for event in events if event.kind in {EventKind.TOOL_CALL, EventKind.API_REQUEST, EventKind.BROWSER_ACTION}),
        llm_calls=sum(1 for event in events if event.kind == EventKind.LLM_CALL_END),
    )
    return Trace(
        trace_id=trace_id,
        tenant_id=raw.get("tenant_id", "tenant_demo"),
        app_id=raw.get("app_id", "support_agent"),
        workflow_hint=raw.get("workflow_hint", "unknown"),
        started_at=parse_time(raw.get("started_at")),
        ended_at=parse_time(raw.get("ended_at")),
        status=Status(raw.get("status", "success")),
        outcome=Outcome(**raw.get("outcome", {})),
        cost=total_cost,
        events=events,
        metadata={**raw.get("metadata", {}), "source": source},
    )


def normalize_event(raw: dict[str, Any], trace_id: str, index: int, slotter: Slotter) -> Event:
    """Normalize one raw event with redaction, slotting, cost, and mutability metadata."""
    event_id = raw.get("event_id") or stable_id("ev", {"trace_id": trace_id, "index": index, "raw": raw})
    input_payload = redact_payload(raw.get("input", {}))
    output_payload = redact_payload(raw.get("output", {}))
    slotted_input, input_slots = slotter.slot_payload(input_payload)
    slotted_output, output_slots = slotter.slot_payload(output_payload)
    kind = EventKind(raw.get("kind", "tool_call"))
    tool = build_tool_schema(raw)
    compiler = EventCompiler(
        slot_values={**input_slots, **output_slots},
        canonical_action=raw.get("canonical_action"),
        is_mutating=tool is not None and tool.mutability != Mutability.READ_ONLY,
    )
    return Event(
        event_id=event_id,
        trace_id=trace_id,
        event_index=int(raw.get("event_index", index)),
        timestamp=parse_time(raw.get("timestamp")),
        kind=kind,
        actor=raw.get("actor", "agent"),
        name=raw.get("name", kind.value),
        status=Status(raw.get("status", "success")),
        input=RedactedPayload(redacted=slotted_input, schema_hash=sha256_json(slotted_input)),
        output=RedactedPayload(redacted=slotted_output, schema_hash=sha256_json(slotted_output)),
        cost=Cost(**raw.get("cost", {})),
        tool=tool,
        risk=EventRisk(**raw.get("risk", {})),
        compiler=compiler,
        metadata=raw.get("metadata", {}),
    )


def build_tool_schema(raw: dict[str, Any]) -> ToolSchema | None:
    """Build a ToolSchema for events that include tool metadata."""
    tool_raw = raw.get("tool")
    if tool_raw is None:
        return None
    return ToolSchema(
        name=tool_raw["name"],
        version=tool_raw.get("version", "local"),
        namespace=tool_raw.get("namespace", "default"),
        input_schema=tool_raw.get("input_schema", {}),
        output_schema=tool_raw.get("output_schema", {}),
        mutability=Mutability(tool_raw.get("mutability", "read_only")),
        idempotency_supported=tool_raw.get("idempotency_supported", False),
        dry_run_supported=tool_raw.get("dry_run_supported", False),
        undo_supported=tool_raw.get("undo_supported", False),
    )
