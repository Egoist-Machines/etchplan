# SPDX-License-Identifier: Apache-2.0
"""Convert Claude Code hook event logs into normalized Etchplan traces.

The hook script appended by ``etch hook install`` writes one JSON object per
PostToolUse/SessionStart/SessionEnd event (plus an ``etchplan_ts`` timestamp) to a
local JSONL file. This module groups those events into per-session traces so
a developer's real agent usage becomes minable trace data.

Honesty notes: sessions carry no task oracle, so outcomes are labeled
``session_ended_unverified`` (metadata records the basis); Bash commands are
classed external_side_effect and file edits reversible_write without
idempotency support, which deliberately keeps them behind the
mutating-without-idempotency compile gate.
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from pathlib import Path
from typing import Any

from etchplan_core.schemas.trace import Trace

from etchplan_ingest.hook_common import _tool_output_payload, event_ts
from etchplan_ingest.normalizer import normalize_trace

READ_ONLY_TOOLS = {"Read", "Glob", "Grep", "WebFetch", "WebSearch", "NotebookRead", "TaskList", "TaskGet", "ToolSearch", "LS"}
REVERSIBLE_WRITE_TOOLS = {"Edit", "Write", "NotebookEdit", "MultiEdit", "TaskCreate", "TaskUpdate"}
MAX_INPUT_FIELD_CHARS = 200


def convert_claude_code_hook_events(path: Path, capture_output_shape: bool = True) -> list[Trace]:
    """Read a hook-event JSONL file and return normalized per-session traces.

    ``capture_output_shape`` (the default) records redactable structured tool outputs (vs. a
    length+hash) so cross-step data-flow bindings can be learned from real sessions. Pass False
    to store only a length+hash (no output content).
    """
    sessions: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        session_id = str(event.get("session_id") or "unknown_session")
        sessions[session_id].append(event)
    traces = []
    for session_id, events in sorted(sessions.items()):
        raw = _session_to_raw_trace(session_id, events, capture_output_shape)
        if raw is not None:
            traces.append(normalize_trace(raw, source="claude_code_hooks"))
    return traces


def _session_to_raw_trace(session_id: str, events: list[dict[str, Any]], capture_output_shape: bool = True) -> dict[str, Any] | None:
    """Build one raw trace dict from a session's hook events."""
    tool_events = [event for event in events if event.get("hook_event_name") == "PostToolUse" and event.get("tool_name")]
    if not tool_events:
        return None
    timestamps = sorted(str(event_ts(event)) for event in events if event_ts(event))
    cwd = str(next((event.get("cwd") for event in events if event.get("cwd")), "")) or "unknown"
    project = re.sub(r"[^0-9a-zA-Z]+", "_", Path(cwd).name).strip("_").lower() or "unknown"
    session_ended = any(event.get("hook_event_name") == "SessionEnd" for event in events)
    steps = [_tool_event_to_step(event, index, capture_output_shape) for index, event in enumerate(tool_events)]
    return {
        "trace_id": f"cc_{session_id[:24]}",
        "tenant_id": "tenant_local",
        "app_id": "claude_code",
        "workflow_hint": f"claude_code_{project}",
        "started_at": timestamps[0] if timestamps else None,
        "ended_at": timestamps[-1] if timestamps else None,
        "status": "success",
        "outcome": {
            "label": "session_ended_unverified" if session_ended else "session_truncated_unverified",
            "score": 1.0 if session_ended else 0.5,
            "human_escalated": False,
        },
        "events": steps,
        "metadata": {
            "session_id": session_id,
            "cwd_project": project,
            "outcome_basis": "no_task_oracle_for_developer_sessions",
            "session_end_seen": session_ended,
        },
    }


def _tool_event_to_step(event: dict[str, Any], index: int, capture_output_shape: bool = True) -> dict[str, Any]:
    """Convert one PostToolUse hook event into a raw tool_call step."""
    tool_name = str(event.get("tool_name"))
    tool_input = event.get("tool_input") if isinstance(event.get("tool_input"), dict) else {}
    response = event.get("tool_response")
    if tool_name in READ_ONLY_TOOLS:
        mutability = "read_only"
    elif tool_name in REVERSIBLE_WRITE_TOOLS:
        mutability = "reversible_write"
    else:
        mutability = "external_side_effect"  # Bash and unknown tools: conservative
    return {
        "kind": "tool_call",
        "name": tool_name,
        "timestamp": event_ts(event),
        "input": _compact_payload(tool_input),
        "output": _tool_output_payload(response, capture_output_shape),
        "cost": {"usd": 0.0, "latency_ms": 0},
        "tool": {
            "name": tool_name,
            "namespace": "claude_code",
            "mutability": mutability,
            "idempotency_supported": False,
        },
        "metadata": {"mutability_basis": "tool_name_classification", "event_index_in_session": index},
    }


def _compact_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Truncate long string fields so traces stay compact before redaction."""
    compact: dict[str, Any] = {}
    for key, value in list(payload.items())[:12]:
        if isinstance(value, str):
            compact[key] = value[:MAX_INPUT_FIELD_CHARS]
        elif isinstance(value, (int, float, bool)) or value is None:
            compact[key] = value
        else:
            compact[key] = f"<{type(value).__name__}:{len(json.dumps(value, default=str))}b>"
    return compact


HOOK_SCRIPT = """#!/bin/sh
# Appends one Claude Code hook event (with timestamp) per line to ~/.etchplan/hook_events.jsonl.
exec python3 -c '
import datetime, json, pathlib, sys
try:
    event = json.load(sys.stdin)
except Exception:
    sys.exit(0)
event["etchplan_ts"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
target = pathlib.Path.home() / ".etchplan"
target.mkdir(exist_ok=True)
with open(target / "hook_events.jsonl", "a", encoding="utf-8") as handle:
    handle.write(json.dumps(event, sort_keys=True, default=str) + "\\n")
'
"""


def hook_settings_snippet(script_path: Path) -> dict[str, Any]:
    """Return the settings.json hooks snippet that wires the capture script."""
    entry = {"hooks": [{"type": "command", "command": str(script_path)}]}
    return {
        "hooks": {
            "PostToolUse": [{"matcher": "*", **entry}],
            "SessionStart": [entry],
            "SessionEnd": [entry],
        }
    }
