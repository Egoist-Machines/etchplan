# SPDX-License-Identifier: Apache-2.0
"""Shared building blocks for agent-harness hook ingestion (Claude Code, Codex, opencode).

Each harness emits tool/lifecycle events with different field names, but they normalize to
the same trace shape. This module holds the harness-agnostic pieces: a mutability classifier
(exact tool-name sets where known, a conservative prefix heuristic otherwise), payload
compaction, and the per-step / per-session raw-trace builders. Harness adapters
(``codex_hook``, ``opencode_hook``) map their raw events onto these.

Conservative by design: anything not clearly a read is treated as a write or side effect, so
shell/exec-style tools land behind the mutating-without-idempotency compile gate.
"""

from __future__ import annotations

import json
from typing import Any

from etchplan_core.hashing import sha256_json

# Exact Claude Code tool names (authoritative where the harness names are stable).
READ_ONLY_TOOLS = {"Read", "Glob", "Grep", "WebFetch", "WebSearch", "NotebookRead", "TaskList", "TaskGet", "ToolSearch", "LS"}
REVERSIBLE_WRITE_TOOLS = {"Edit", "Write", "NotebookEdit", "MultiEdit", "TaskCreate", "TaskUpdate"}
# Verb prefixes for harnesses with arbitrary/snake_case tool names (Codex, opencode, MCP).
READ_PREFIXES = ("read", "get", "list", "search", "show", "grep", "glob", "cat", "view", "find", "fetch", "describe", "ls")
WRITE_PREFIXES = ("write", "edit", "apply", "create", "update", "patch", "insert", "append", "delete", "remove", "rename", "move", "mkdir", "set", "put")
MAX_INPUT_FIELD_CHARS = 200


def event_ts(event: dict[str, Any]) -> Any:
    """Return a hook event's capture timestamp.

    New capture scripts stamp ``etchplan_ts``; hooks installed before the project
    rename stamped ``aec_ts``. Accept either so captures from an older installed
    hook still import until the user re-runs ``etch setup``/``etch hook install``.
    """
    return event.get("etchplan_ts") or event.get("aec_ts")


def classify_mutability(name: str, read_only: set[str] | None = None, reversible: set[str] | None = None) -> str:
    """Classify a tool's mutability from its name (exact sets first, then a verb heuristic)."""
    read_only = read_only if read_only is not None else READ_ONLY_TOOLS
    reversible = reversible if reversible is not None else REVERSIBLE_WRITE_TOOLS
    if name in read_only:
        return "read_only"
    if name in reversible:
        return "reversible_write"
    base = name.lower().split(".")[-1]
    if base.startswith(READ_PREFIXES):
        return "read_only"
    if base.startswith(WRITE_PREFIXES):
        return "reversible_write"
    return "external_side_effect"  # shell/exec and unknown tools: conservative


def compact_payload(payload: dict[str, Any]) -> dict[str, Any]:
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


def compact_output(value: Any, depth: int = 0, max_depth: int = 6, max_list: int = 8, max_str: int = 200) -> Any:
    """Structure-preserving compaction of a tool OUTPUT: keep field paths, truncate leaf values.

    Unlike the hash-only capture, this retains the response's field structure so cross-step data-flow
    bindings (and meta-tool detection) can be learned. The normalizer redacts/slots the result, so
    secrets/PII are not persisted; long strings are truncated and deep nesting is bounded.
    """
    if depth >= max_depth:
        return "<deep>"
    if isinstance(value, dict):
        return {str(key): compact_output(item, depth + 1, max_depth, max_list, max_str) for key, item in list(value.items())[:24]}
    if isinstance(value, list):
        return [compact_output(item, depth + 1, max_depth, max_list, max_str) for item in value[:max_list]]
    if isinstance(value, str):
        return value[:max_str]
    return value


def _tool_output_payload(response: Any, capture_output_shape: bool) -> dict[str, Any]:
    """Build the step's output payload: a redactable structured shape by default, or hash-only (length+sha) when ``capture_output_shape`` is False."""
    sha = {"response_sha": sha256_json({"response": str(response)[:2000]})[:16]} if response is not None else {}
    if not capture_output_shape:
        return {"response_chars": len(json.dumps(response, default=str)) if response is not None else 0, **sha}
    shaped = compact_output(response)
    fields = shaped if isinstance(shaped, dict) else {"value": shaped}
    return {**fields, **sha}


def build_tool_step(*, name: str, namespace: str, tool_input: Any, response: Any, timestamp: Any, index: int, mutability: str, capture_output_shape: bool = True) -> dict[str, Any]:
    """Build one normalized tool_call step (shape shared with the Claude Code adapter).

    With ``capture_output_shape`` (the default) the tool's OUTPUT is captured as a redactable structured
    shape (field paths + values truncated to 200 chars, then run through the normalizer's secret/PII
    redaction) instead of a length+hash, so cross-step data-flow bindings can be learned from real
    sessions. Pass ``capture_output_shape=False`` to store only a length+hash (no output content).
    """
    tool_input = tool_input if isinstance(tool_input, dict) else ({} if tool_input is None else {"value": tool_input})
    return {
        "kind": "tool_call",
        "name": name,
        "timestamp": timestamp,
        "input": compact_payload(tool_input),
        "output": _tool_output_payload(response, capture_output_shape),
        "cost": {"usd": 0.0, "latency_ms": 0},
        "tool": {"name": name, "namespace": namespace, "mutability": mutability, "idempotency_supported": False},
        "metadata": {"mutability_basis": "tool_name_classification", "event_index_in_session": index},
    }


def build_raw_trace(*, trace_id: str, app_id: str, workflow_hint: str, session_id: str, timestamps: list[str], session_ended: bool, steps: list[dict[str, Any]], extra_metadata: dict[str, Any] | None = None) -> dict[str, Any]:
    """Assemble one raw trace dict from normalized steps (no task oracle → unverified outcome)."""
    return {
        "trace_id": trace_id,
        "tenant_id": "tenant_local",
        "app_id": app_id,
        "workflow_hint": workflow_hint,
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
            "outcome_basis": "no_task_oracle_for_developer_sessions",
            "session_end_seen": session_ended,
            **(extra_metadata or {}),
        },
    }
