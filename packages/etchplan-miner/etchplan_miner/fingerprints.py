# SPDX-License-Identifier: Apache-2.0
"""Canonical action fingerprinting for normalized trace events."""

from __future__ import annotations

from typing import Any

from etchplan_core.hashing import sha256_json
from etchplan_core.schemas.trace import Event, Trace


def argument_shape(payload: dict[str, Any]) -> dict[str, str]:
    """Return a structural argument shape that ignores concrete slotted values."""
    shape: dict[str, str] = {}
    for key, value in sorted(payload.items()):
        if isinstance(value, dict):
            shape[key] = "object"
        elif isinstance(value, list):
            shape[key] = "array"
        else:
            shape[key] = type(value).__name__
    return shape


def canonical_action(event: Event) -> str:
    """Build a readable canonical action label from event kind, tool, and argument names."""
    if event.compiler.canonical_action:
        return event.compiler.canonical_action
    prefix = event.tool.name if event.tool is not None else event.name
    args = ",".join(sorted(event.input.redacted.keys()))
    return f"{event.kind.value}:{prefix}({args})"


def fingerprint_event(event: Event, level: str = "action_shape") -> str:
    """Return a stable fingerprint at tool, schema, argument-shape, or full-event level."""
    if level == "tool":
        payload = {"kind": event.kind.value, "tool": event.tool.name if event.tool else event.name}
    elif level == "schema":
        payload = {"kind": event.kind.value, "input_schema": event.input.schema_hash, "output_schema": event.output.schema_hash}
    elif level == "full":
        payload = event.model_dump(mode="json")
    else:
        payload = {
            "kind": event.kind.value,
            "action": canonical_action(event),
            "shape": argument_shape(event.input.redacted),
        }
    return sha256_json(payload)


def fingerprint_trace(trace: Trace, level: str = "action_shape") -> Trace:
    """Annotate each event in a trace with a canonical action and fingerprint."""
    for event in trace.events:
        event.compiler.canonical_action = canonical_action(event)
        event.compiler.fingerprint = fingerprint_event(event, level=level)
    return trace
