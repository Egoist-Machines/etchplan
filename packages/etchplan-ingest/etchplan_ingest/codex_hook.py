# SPDX-License-Identifier: Apache-2.0
"""Convert OpenAI Codex hook event logs into normalized Etchplan traces.

Codex exposes a hook system (``$CODEX_HOME/hooks.json`` / ``config.toml [hooks]``) where each
command hook receives one JSON object on stdin, close in spirit to Claude Code's hooks, so
the capture + normalization path mirrors ``claude_code_hook``. The event field names differ and
are still evolving, so the converter reads them tolerantly (multiple candidate keys per field).

CAVEAT (verify against current Codex docs at https://developers.openai.com/codex/hooks): Codex
``post_tool_use`` does not fire for every tool class (e.g. web search / some non-shell surfaces),
so this captures *coding-action* traces, not universal tool capture. Market/scope it that way.
"""

from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path
from typing import Any

from etchplan_core.schemas.trace import Trace

from etchplan_ingest.hook_common import build_raw_trace, build_tool_step, classify_mutability, event_ts
from etchplan_ingest.normalizer import normalize_trace

# The capture script (written by `etch hook install codex`): append each hook event + a timestamp.
CODEX_HOOK_SCRIPT = """#!/bin/sh
# Appends one Codex hook event (with timestamp) per line to ~/.etchplan/hook_events_codex.jsonl.
exec python3 -c '
import datetime, json, pathlib, sys
try:
    event = json.load(sys.stdin)
except Exception:
    sys.exit(0)
event["etchplan_ts"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
target = pathlib.Path.home() / ".etchplan"
target.mkdir(exist_ok=True)
with open(target / "hook_events_codex.jsonl", "a", encoding="utf-8") as handle:
    handle.write(json.dumps(event, sort_keys=True, default=str) + "\\n")
'
"""


def codex_hooks_config(script_path: Path) -> dict[str, Any]:
    """Return a ``hooks.json`` / ``config.toml [hooks]`` snippet wiring the capture script.

    Current Codex mirrors Claude Code's hook schema: PascalCase event names and a
    ``{matcher, hooks: [...]}`` shape, configured in ``$CODEX_HOME/hooks.json`` or a
    ``[hooks]`` table in ``config.toml``. We capture PostToolUse (each completed tool
    call), SessionStart, and Stop. Note PostToolUse does NOT fire for every tool class
    (e.g. web search), so this captures coding-action + MCP traces, not universal tool
    capture. The converter lowercases event names, so it reads either casing.
    """
    entry = {"hooks": [{"type": "command", "command": str(script_path)}]}
    return {
        "hooks": {
            "PostToolUse": [{"matcher": "*", **entry}],
            "SessionStart": [entry],
            "Stop": [entry],
        }
    }


def _first(event: dict[str, Any], keys: tuple[str, ...]) -> Any:
    """Return the first present, non-empty value among candidate keys."""
    for key in keys:
        if event.get(key) not in (None, ""):
            return event.get(key)
    return None


def _event_type(event: dict[str, Any]) -> str:
    """Normalized lowercase event-type string from whichever key the harness used."""
    return str(_first(event, ("hook_event_name", "event", "type", "hook", "name")) or "").lower()


def _is_post_tool(event: dict[str, Any]) -> bool:
    """True for a completed tool call: a post-tool event, or one with a tool name + a response."""
    etype = _event_type(event)
    if "pre" in etype and "tool" in etype:
        return False  # skip pre-tool events to avoid double counting
    tool = _first(event, ("tool_name", "tool", "tool_call", "name"))
    has_response = _first(event, ("tool_response", "output", "result", "response")) is not None
    return bool(tool) and (("post" in etype and "tool" in etype) or has_response or etype in {"", "tool"})


def _is_session_end(event: dict[str, Any]) -> bool:
    """True for a session/turn-ending event."""
    etype = _event_type(event)
    return any(token in etype for token in ("stop", "session_end", "sessionend", "end", "turn_end"))


def convert_codex_hook_events(path: Path, capture_output_shape: bool = True) -> list[Trace]:
    """Read a Codex hook-event JSONL file and return normalized per-session traces.

    ``capture_output_shape`` (the default) records redactable structured tool outputs (vs. a
    length+hash) so cross-step data-flow bindings can be learned from real sessions. Pass False
    to store only a length+hash (no output content).
    """
    sessions: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        session_id = str(_first(event, ("session_id", "conversation_id", "thread_id", "turn_id")) or "unknown_session")
        sessions[session_id].append(event)
    traces: list[Trace] = []
    for session_id, events in sorted(sessions.items()):
        tool_events = [event for event in events if _is_post_tool(event)]
        if not tool_events:
            continue
        timestamps = sorted(str(event_ts(event)) for event in events if event_ts(event))
        session_ended = any(_is_session_end(event) for event in events)
        steps = []
        for index, event in enumerate(tool_events):
            name = str(_first(event, ("tool_name", "tool", "tool_call", "name")))
            steps.append(build_tool_step(
                name=name,
                namespace="codex",
                tool_input=_first(event, ("tool_input", "input", "arguments", "args", "params")),
                response=_first(event, ("tool_response", "output", "result", "response")),
                timestamp=event_ts(event),
                index=index,
                mutability=classify_mutability(name),
                capture_output_shape=capture_output_shape,
            ))
        raw = build_raw_trace(
            trace_id=f"codex_{session_id[:24]}",
            app_id="codex",
            workflow_hint="codex_session",
            session_id=session_id,
            timestamps=timestamps,
            session_ended=session_ended,
            steps=steps,
            extra_metadata={"harness": "codex", "capture_caveat": "post_tool_use may not fire for all tool classes"},
        )
        traces.append(normalize_trace(raw, source="codex_hooks"))
    return traces
