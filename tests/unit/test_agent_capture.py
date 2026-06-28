# SPDX-License-Identifier: Apache-2.0
"""Tests for agent computer-use capture (browser + coordinate adapters) and parameterized replay."""

from __future__ import annotations

import pytest
from etchplan_actions.desktop_ir import DesktopAction, actions_from_events
from etchplan_compiler.desktop_plan import compile_desktop_routine_to_plan
from etchplan_core.schemas.common import EventKind
from etchplan_ingest.agent_capture import convert_agent_computer_use
from etchplan_miner.sequence_mining import mine_patterns
from etchplan_runtime.templating import resolve_value


def _search(sid: str, term: str) -> list[dict]:
    """A Claude-in-Chrome search session: navigate, find the box, click it, type, submit."""
    return [
        {"session_id": sid, "tool": "navigate", "input": {"url": "https://duckduckgo.com"}},
        {"session_id": sid, "tool": "find", "input": {"query": "search box"}},
        {"session_id": sid, "tool": "computer", "input": {"action": "left_click"}},
        {"session_id": sid, "tool": "computer", "input": {"action": "type", "text": term}},
        {"session_id": sid, "tool": "computer", "input": {"action": "key", "text": "Return"}},
    ]


def test_claude_in_chrome_log_yields_named_browser_actions() -> None:
    """Semantic browser calls become browser_action events bound to element names and host, no pixels."""
    traces = convert_agent_computer_use(_search("s1", "etchplan"), adapter="claude_in_chrome")
    assert len(traces) == 1
    events = traces[0].events
    assert all(e.kind == EventKind.BROWSER_ACTION for e in events)
    assert [e.compiler.canonical_action for e in events] == [
        "browser:navigate:duckduckgo.com",
        "browser:click:search box",   # named from the preceding find, not a coordinate
        "browser:type",
        "browser:key:Return",
    ]


def test_claude_in_chrome_workflow_mines_across_sessions() -> None:
    """Repeated agent search sessions with varied terms mine into one recurring browser workflow."""
    calls = _search("s1", "a") + _search("s2", "b") + _search("s3", "c")
    traces = convert_agent_computer_use(calls, adapter="claude_in_chrome")
    patterns = mine_patterns(traces, min_support=2)
    assert patterns and patterns[0].support == 3
    assert patterns[0].steps[0].canonical_action == "browser:navigate:duckduckgo.com"


def test_computer_tool_grounds_named_clicks_and_flags_ungrounded_ones() -> None:
    """The coordinate computer tool keeps named clicks semantic and degrades bare coordinates to pixels."""
    calls = [
        {"session_id": "d1", "action": "left_click", "coordinate": [120, 40], "name": "New Note", "menu_path": ["File", "New Note"], "app": "Notes"},
        {"session_id": "d1", "action": "type", "text": "hello", "app": "Notes"},
        {"session_id": "d1", "action": "left_click", "coordinate": [300, 500], "app": "Notes"},
    ]
    traces = convert_agent_computer_use(calls, adapter="computer_tool")
    ops = [e.compiler.canonical_action for e in traces[0].events]
    assert "Notes:select_menu:File>New Note" in ops
    assert "pixel_click:unsafe" in ops  # the bare coordinate click degrades honestly


def test_unknown_adapter_is_rejected() -> None:
    """An unknown adapter name is a clear error, not a silent empty result."""
    with pytest.raises(ValueError, match="adapter"):
        convert_agent_computer_use([], adapter="nope")


def test_parameterized_replay_binds_fresh_arguments() -> None:
    """parameterize=True lifts variable fields to inputs; structural separators stay constant."""
    routine = [
        DesktopAction("open_app", app="Notes"),
        DesktopAction("select_menu", app="Notes", args={"path": ["File", "New Note"]}),
        DesktopAction("keystroke", app="Notes", args={"keys": "captured title"}),
        DesktopAction("keystroke", app="Notes", args={"keys": "\n"}),       # separator, must stay constant
        DesktopAction("keystroke", app="Notes", args={"keys": "captured body"}),
    ]
    plan = compile_desktop_routine_to_plan(routine, name="notes", parameterize=True)
    params = plan.inputs["schema"]["properties"]
    assert set(params) == {"p0", "p1"}  # two real text fields; the newline is not a parameter

    exec_node = next(n for n in plan.nodes if n.id == "execute")
    bound = resolve_value(exec_node.args, {"inputs": {"p0": "Groceries", "p1": "milk, eggs"}, "vars": {}, "runtime": {}})
    typed = [a["args"]["keys"] for a in bound["actions"] if a["op"] == "keystroke"]
    assert typed == ["Groceries", "\n", "milk, eggs"]  # fresh args bound; separator preserved


def test_parameterization_replaces_redacted_placeholder_with_an_input() -> None:
    """A redacted captured value (e.g. an email) becomes a bound input, not a baked placeholder."""
    calls = [
        {"session_id": "m1", "action": "left_click", "name": "New Message", "menu_path": ["File", "New Message"], "app": "Mail"},
        {"session_id": "m1", "action": "type", "text": "jane@example.com", "app": "Mail"},
    ]
    trace = convert_agent_computer_use(calls, adapter="computer_tool")[0]
    routine = actions_from_events(trace.events)
    # The captured recipient is redacted in the trace; parameterization turns it into an input.
    plan = compile_desktop_routine_to_plan(routine, name="mail", parameterize=True)
    serialized = next(n for n in plan.nodes if n.id == "execute").args["actions"]
    keystrokes = [a["args"]["keys"] for a in serialized if a["op"] == "keystroke"]
    assert keystrokes and all(k.startswith("{{ inputs.") for k in keystrokes)
    assert "jane@example.com" not in str(serialized) and "REDACTED" not in str(serialized)
