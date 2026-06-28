# SPDX-License-Identifier: Apache-2.0
"""Opt-in structured output capture (fork-a): recovers cross-step data-flow bindings from real captures."""

from __future__ import annotations

import json
from pathlib import Path

from etchplan_compiler.meta_tools import detect_meta_tool_spans
from etchplan_ingest.claude_code_hook import convert_claude_code_hook_events
from etchplan_ingest.hook_common import compact_output
from etchplan_miner.sequence_mining import mine_patterns


def _session(session_id: str, ident: str) -> list[dict]:
    """A 2-tool session where the second tool's input flows from the first tool's output `id`."""
    return [
        {"session_id": session_id, "hook_event_name": "SessionStart", "etchplan_ts": "2026-06-22T08:00:00+00:00"},
        {"session_id": session_id, "hook_event_name": "PostToolUse", "tool_name": "crm.lookup",
         "tool_input": {"query": "by-name"}, "tool_response": {"id": ident, "tier": "gold"}, "etchplan_ts": "2026-06-22T08:00:01+00:00"},
        {"session_id": session_id, "hook_event_name": "PostToolUse", "tool_name": "orders.list",
         "tool_input": {"customer_id": ident}, "tool_response": {"orders": [f"ord_{ident}"]}, "etchplan_ts": "2026-06-22T08:00:02+00:00"},
        {"session_id": session_id, "hook_event_name": "SessionEnd", "etchplan_ts": "2026-06-22T08:00:03+00:00"},
    ]


def _flow_bindings(path: Path, capture_output_shape: bool) -> int:
    traces = convert_claude_code_hook_events(path, capture_output_shape=capture_output_shape)
    patterns = mine_patterns(traces, min_support=2)
    return sum(1 for pattern in patterns for step in pattern.steps for binding in step.arg_bindings.values() if binding.startswith("flow:"))


def test_structured_capture_recovers_flow_bindings(tmp_path: Path) -> None:
    """Default hash-only capture starves the binder; opt-in structured capture recovers data flow."""
    lines = [json.dumps(event) for session, ident in [("s1", "cust_A"), ("s2", "cust_B")] for event in _session(session, ident)]
    path = tmp_path / "hook_events.jsonl"
    path.write_text("\n".join(lines), encoding="utf-8")
    assert _flow_bindings(path, capture_output_shape=False) == 0  # hash-only: outputs are opaque
    assert _flow_bindings(path, capture_output_shape=True) >= 1  # structured: orders.list.customer_id ← crm.lookup.id


def _meta_tool_span(path: Path) -> dict:
    """Mine a structured capture and return the single detected meta-tool span (crm.lookup → orders.list)."""
    traces = convert_claude_code_hook_events(path, capture_output_shape=True)
    patterns = mine_patterns(traces, min_support=2)
    spans = [span for pattern in patterns for span in detect_meta_tool_spans(pattern)]
    assert len(spans) == 1, spans
    return spans[0]


def test_flow_evidence_marks_varying_flow_as_genuine(tmp_path: Path) -> None:
    """A flow whose source value VARIES across occurrences is classified as a genuine data dependency."""
    lines = [json.dumps(event) for session, ident in [("s1", "cust_A"), ("s2", "cust_B")] for event in _session(session, ident)]
    path = tmp_path / "varying.jsonl"
    path.write_text("\n".join(lines), encoding="utf-8")
    span = _meta_tool_span(path)
    assert span["internal_flows"] == 1
    assert span["varying_flows"] == 1 and span["constant_flows"] == 0  # customer_id differed A vs B → real flow


def _session_const(session_id: str, ident: str) -> list[dict]:
    """A 2-tool session whose second tool consumes a NON-slotted constant (`tier`) from the first's output."""
    return [
        {"session_id": session_id, "hook_event_name": "SessionStart", "etchplan_ts": "2026-06-22T08:00:00+00:00"},
        {"session_id": session_id, "hook_event_name": "PostToolUse", "tool_name": "crm.lookup",
         "tool_input": {"query": "by-name"}, "tool_response": {"id": ident, "tier": "gold"}, "etchplan_ts": "2026-06-22T08:00:01+00:00"},
        {"session_id": session_id, "hook_event_name": "PostToolUse", "tool_name": "orders.list",
         "tool_input": {"tier": "gold"}, "tool_response": {"orders": [f"ord_{ident}"]}, "etchplan_ts": "2026-06-22T08:00:02+00:00"},
        {"session_id": session_id, "hook_event_name": "SessionEnd", "etchplan_ts": "2026-06-22T08:00:03+00:00"},
    ]


def test_flow_evidence_marks_constant_flow_as_observed_constant(tmp_path: Path) -> None:
    """A NON-slotted flow whose value never varies is flagged constant, observationally a const."""
    lines = [json.dumps(event) for session, ident in [("s1", "cust_A"), ("s2", "cust_B")] for event in _session_const(session, ident)]
    path = tmp_path / "constant.jsonl"
    path.write_text("\n".join(lines), encoding="utf-8")
    span = _meta_tool_span(path)
    assert span["internal_flows"] == 1  # orders.list.tier ← crm.lookup.tier, always "gold"
    assert span["constant_flows"] == 1 and span["varying_flows"] == 0  # value never varied → flow is illusory


def test_capture_outputs_is_on_by_default(tmp_path: Path) -> None:
    """Structured output capture is the default: data-flow bindings are recovered without any flag."""
    lines = [json.dumps(event) for session, ident in [("s1", "cust_A"), ("s2", "cust_B")] for event in _session(session, ident)]
    path = tmp_path / "hook_events.jsonl"
    path.write_text("\n".join(lines), encoding="utf-8")
    traces = convert_claude_code_hook_events(path)  # no capture_output_shape arg -> uses the default
    patterns = mine_patterns(traces, min_support=2)
    flows = sum(1 for pattern in patterns for step in pattern.steps for binding in step.arg_bindings.values() if binding.startswith("flow:"))
    assert flows >= 1  # default is now structured, so the cross-step flow is recovered out of the box


def test_compact_output_preserves_structure_and_truncates() -> None:
    """The compactor keeps field paths (for binding) but truncates long strings and bounds depth."""
    out = compact_output({"id": "x", "blob": "y" * 500, "nested": {"k": [1, 2, 3]}})
    assert set(out) == {"id", "blob", "nested"}
    assert len(out["blob"]) == 200
    assert out["nested"] == {"k": [1, 2, 3]}
