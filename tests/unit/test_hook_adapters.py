"""Tests for Codex + opencode hook ingestion and the shared mutability heuristic."""

from __future__ import annotations

import json
from pathlib import Path

from etchplan_ingest.codex_hook import convert_codex_hook_events
from etchplan_ingest.hook_common import classify_mutability
from etchplan_ingest.opencode_hook import convert_opencode_events


def _write(tmp_path: Path, name: str, lines: list[dict]) -> Path:
    path = tmp_path / name
    path.write_text("\n".join(json.dumps(line) for line in lines), encoding="utf-8")
    return path


def test_classify_mutability_heuristic() -> None:
    """Exact Claude sets win; otherwise a verb-prefix heuristic, conservative by default."""
    assert classify_mutability("Read") == "read_only" and classify_mutability("Edit") == "reversible_write"
    assert classify_mutability("read_file") == "read_only" and classify_mutability("list_files") == "read_only"
    assert classify_mutability("apply_patch") == "reversible_write" and classify_mutability("write_file") == "reversible_write"
    assert classify_mutability("shell") == "external_side_effect" and classify_mutability("exec") == "external_side_effect"


def test_codex_converter_is_field_tolerant(tmp_path) -> None:
    """Codex events normalize across alternate field names; pre-tool events are skipped."""
    lines = [
        {"session_id": "c1", "hook_event_name": "session_start", "etchplan_ts": "2026-06-14T08:00:00+00:00"},
        {"session_id": "c1", "hook_event_name": "post_tool_use", "tool_name": "read_file", "tool_input": {"path": "/x"}, "tool_response": "data", "etchplan_ts": "2026-06-14T08:00:01+00:00"},
        {"session_id": "c1", "hook_event_name": "pre_tool_use", "tool_name": "shell", "etchplan_ts": "2026-06-14T08:00:02+00:00"},
        {"session_id": "c1", "event": "post_tool_use", "tool": "shell", "output": "ok", "etchplan_ts": "2026-06-14T08:00:03+00:00"},
        {"session_id": "c1", "hook_event_name": "stop", "etchplan_ts": "2026-06-14T08:00:04+00:00"},
    ]
    traces = convert_codex_hook_events(_write(tmp_path, "hook_events_codex.jsonl", lines))
    assert len(traces) == 1
    trace = traces[0]
    assert trace.app_id == "codex"
    assert [event.name for event in trace.events] == ["read_file", "shell"]  # pre-tool skipped
    by_name = {event.name: event for event in trace.events}
    assert by_name["read_file"].tool.mutability.value == "read_only"
    assert by_name["shell"].tool.mutability.value == "external_side_effect"
    assert trace.outcome.label == "session_ended_unverified"  # 'stop' seen


def test_opencode_converter(tmp_path) -> None:
    """opencode plugin events become one trace with heuristic mutability + session-end detection."""
    lines = [
        {"session_id": "o1", "event": "tool.execute.after", "tool": "edit", "input": {"path": "/a"}, "output": {"title": "edited"}, "etchplan_ts": "2026-06-14T09:00:00+00:00"},
        {"session_id": "o1", "event": "tool.execute.after", "tool": "grep", "input": {"q": "x"}, "output": {"title": "3 matches"}, "etchplan_ts": "2026-06-14T09:00:01+00:00"},
        {"session_id": "o1", "event": "session.idle", "etchplan_ts": "2026-06-14T09:00:02+00:00"},
    ]
    traces = convert_opencode_events(_write(tmp_path, "hook_events_opencode.jsonl", lines))
    assert len(traces) == 1
    trace = traces[0]
    assert trace.app_id == "opencode" and len(trace.events) == 2
    by_name = {event.name: event for event in trace.events}
    assert by_name["edit"].tool.mutability.value == "reversible_write"
    assert by_name["grep"].tool.mutability.value == "read_only"
    assert trace.outcome.label == "session_ended_unverified"  # session.idle seen


def test_distinct_codex_sessions_yield_distinct_traces(tmp_path) -> None:
    """Each Codex session id produces its own trace."""
    lines = [
        {"session_id": "a", "event": "post_tool_use", "tool": "read_file", "output": "1", "etchplan_ts": "2026-06-14T08:00:00+00:00"},
        {"session_id": "b", "event": "post_tool_use", "tool": "read_file", "output": "1", "etchplan_ts": "2026-06-14T08:00:00+00:00"},
    ]
    traces = convert_codex_hook_events(_write(tmp_path, "hook_events_codex.jsonl", lines))
    assert {trace.metadata["session_id"] for trace in traces} == {"a", "b"}
