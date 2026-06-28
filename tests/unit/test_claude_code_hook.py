"""Tests for Claude Code hook-event ingestion into normalized traces."""

from __future__ import annotations

import json
from pathlib import Path

from etchplan_compiler.planner import PlanSynthesisError, compile_pattern
from etchplan_ingest.claude_code_hook import convert_claude_code_hook_events, hook_settings_snippet
from etchplan_miner.sequence_mining import mine_patterns


def _write_session(tmp_path: Path, lines: list[dict]) -> Path:
    """Write hook-event dicts to a JSONL file and return its path."""
    path = tmp_path / "hook_events.jsonl"
    path.write_text("\n".join(json.dumps(line) for line in lines), encoding="utf-8")
    return path


def _tool_event(session: str, tool: str, index: int, tool_input: dict | None = None) -> dict:
    """Build one PostToolUse hook event."""
    return {
        "session_id": session,
        "hook_event_name": "PostToolUse",
        "tool_name": tool,
        "tool_input": tool_input or {},
        "tool_response": "x" * 20,
        "cwd": "/home/u/myproj",
        "etchplan_ts": f"2026-06-13T08:00:{index:02d}+00:00",
    }


def test_session_converts_to_one_trace_with_classified_mutability(tmp_path) -> None:
    """A session's PostToolUse events become one trace with risk-graded tools."""
    lines = [
        {"session_id": "s1", "hook_event_name": "SessionStart", "cwd": "/home/u/myproj", "etchplan_ts": "2026-06-13T08:00:00+00:00"},
        _tool_event("s1", "Read", 1, {"file_path": "/home/u/myproj/a.py"}),
        _tool_event("s1", "Bash", 2, {"command": "pytest -q"}),
        _tool_event("s1", "Edit", 3, {"file_path": "/home/u/myproj/a.py", "old_string": "a", "new_string": "b"}),
        {"session_id": "s1", "hook_event_name": "SessionEnd", "cwd": "/home/u/myproj", "etchplan_ts": "2026-06-13T08:00:09+00:00"},
    ]
    traces = convert_claude_code_hook_events(_write_session(tmp_path, lines))
    assert len(traces) == 1
    trace = traces[0]
    assert trace.workflow_hint == "claude_code_myproj"
    assert len(trace.events) == 3  # only PostToolUse events
    assert trace.outcome.label == "session_ended_unverified"
    by_name = {event.name: event for event in trace.events}
    assert by_name["Read"].tool.mutability.value == "read_only"
    assert by_name["Bash"].tool.mutability.value == "external_side_effect"
    assert by_name["Edit"].tool.mutability.value == "reversible_write"
    # Mutating hook tools carry no idempotency support and escalated risk.
    assert by_name["Bash"].risk.level == "high" and not by_name["Bash"].tool.idempotency_supported
    assert by_name["Edit"].risk.level == "high"


def test_distinct_sessions_yield_distinct_traces(tmp_path) -> None:
    """Each session id produces its own trace."""
    lines = [_tool_event("s1", "Read", 1), _tool_event("s2", "Grep", 1)]
    traces = convert_claude_code_hook_events(_write_session(tmp_path, lines))
    assert len(traces) == 2
    assert {trace.metadata["session_id"] for trace in traces} == {"s1", "s2"}


def test_truncated_session_without_end_is_labeled_unverified(tmp_path) -> None:
    """A session missing SessionEnd is labeled truncated, not ended."""
    lines = [_tool_event("s1", "Read", 1), _tool_event("s1", "Glob", 2)]
    trace = convert_claude_code_hook_events(_write_session(tmp_path, lines))[0]
    assert trace.outcome.label == "session_truncated_unverified"


def test_repeated_live_mutation_pattern_refuses_to_compile(tmp_path) -> None:
    """A mined claude-code pattern with a live Bash step is blocked at compile time.

    Hook traces ingest freely, but their non-idempotent mutations cannot be
    compiled into a fast path.
    """
    lines = []
    for session in range(5):
        lines.append({"session_id": f"s{session}", "hook_event_name": "SessionStart", "cwd": "/home/u/proj", "etchplan_ts": f"2026-06-13T08:0{session}:00+00:00"})
        lines.append(_tool_event(f"s{session}", "Read", 1, {"file_path": "/home/u/proj/x.py"}))
        lines.append(_tool_event(f"s{session}", "Bash", 2, {"command": "make build"}))
        lines.append({"session_id": f"s{session}", "hook_event_name": "SessionEnd", "cwd": "/home/u/proj", "etchplan_ts": f"2026-06-13T08:0{session}:09+00:00"})
    traces = convert_claude_code_hook_events(_write_session(tmp_path, lines))
    patterns = mine_patterns(traces, min_support=5)
    bash_patterns = [p for p in patterns if any(step.name == "Bash" for step in p.steps)]
    assert bash_patterns, "expected a mined pattern containing the repeated Bash step"
    try:
        compile_pattern(bash_patterns[0])
        raise AssertionError("expected PlanSynthesisError for live mutation without idempotency")
    except PlanSynthesisError as exc:
        assert "idempotency" in str(exc)


def test_settings_snippet_wires_all_three_events() -> None:
    """The install snippet covers PostToolUse, SessionStart, and SessionEnd."""
    snippet = hook_settings_snippet(Path("/x/etch-claude-hook.sh"))
    assert set(snippet["hooks"]) == {"PostToolUse", "SessionStart", "SessionEnd"}
