"""Schema behavior tests for traces, events, and plan mutation safety."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from etchplan_core.schemas.common import EventKind, Mutability, Status
from etchplan_core.schemas.plan import ExecutionPlan
from etchplan_core.schemas.trace import Event, ToolSchema, Trace
from etchplan_ingest.jsonl_importer import read_jsonl
from pydantic import ValidationError


def test_toy_traces_are_valid_and_ordered() -> None:
    """Toy traces validate with ordered events and supported event kinds."""
    traces = read_jsonl(__import__("pathlib").Path("examples/toy_refund_agent/traces.jsonl"))
    assert len(traces) == 20
    assert all(trace.events == sorted(trace.events, key=lambda event: event.event_index) for trace in traces)
    assert any(event.kind == EventKind.BROWSER_ACTION for trace in traces for event in trace.events) is False


def test_duplicate_event_indexes_are_rejected() -> None:
    """Trace validation rejects duplicate event indexes."""
    event = Event(event_id="ev_1", trace_id="tr_1", event_index=0, kind=EventKind.USER_MESSAGE, name="message")
    duplicate = Event(event_id="ev_2", trace_id="tr_1", event_index=0, kind=EventKind.AGENT_MESSAGE, name="reply")
    with pytest.raises(ValidationError):
        Trace(trace_id="tr_1", started_at=datetime.now(UTC), ended_at=datetime.now(UTC), status=Status.SUCCESS, events=[event, duplicate])


def test_mutating_events_without_idempotency_escalate_risk() -> None:
    """Mutating tool events without idempotency ingest with escalated risk.

    The hard requirement moved to compile time: such steps are synthesis
    errors and compile-safety blockers, but real-world traces (shell commands,
    file edits) must still normalize.
    """
    event = Event(
        event_id="ev_mutating",
        trace_id="tr_1",
        event_index=0,
        kind=EventKind.TOOL_CALL,
        name="billing.create_refund",
        tool=ToolSchema(name="billing.create_refund", mutability=Mutability.REVERSIBLE_WRITE),
    )
    assert event.compiler.is_mutating
    assert event.risk.level == "high"
    assert event.risk.requires_approval


def test_plan_validation_rejects_live_mutation_without_key() -> None:
    """ExecutionPlan validation rejects live mutating nodes without idempotency keys."""
    payload = {
        "apiVersion": "etchplan/v1alpha1",
        "kind": "ExecutionPlan",
        "metadata": {"plan_id": "p", "plan_version_id": "pv", "name": "n", "description": "d", "source_patterns": ["x"], "created_at": "2026-06-05T00:00:00Z"},
        "selector": {"workflow": "support_refund"},
        "budget": {},
        "inputs": {"schema": {}},
        "nodes": [{"id": "mutation_gate", "type": "policy.check"}, {"id": "create_refund", "type": "tool.call", "tool": "billing.create_refund", "mode": "live", "args": {}}],
        "outputs": {},
        "fallbacks": {"fallback_original_agent": {"type": "agent.invoke"}},
        "runtime_policies": {},
    }
    with pytest.raises(ValidationError):
        ExecutionPlan.model_validate(payload)
