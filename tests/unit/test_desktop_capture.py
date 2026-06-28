# SPDX-License-Identifier: Apache-2.0
"""Tests for macOS GUI capture: raw observations -> desktop_action traces -> mine -> compile -> replay.

These exercise the pure capture converter and the desktop replay path end to end. The live recorder
(``record_session``) needs PyObjC and Accessibility permission, so only its refuse-without-them guard
is tested here; the conversion, mining, reconstruction, and trust-loop replay are fully covered.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from etchplan_actions.desktop_ir import DesktopAction, action_canonical, actions_from_events, compile_to_applescript
from etchplan_actions.desktop_registry import desktop_registry, desktop_registry_live
from etchplan_compiler.desktop_plan import compile_desktop_routine_to_plan
from etchplan_core.schemas.common import EventKind, Mutability
from etchplan_ingest.desktop_capture import capture_events_to_actions, convert_desktop_capture_events, record_session
from etchplan_miner.sequence_mining import mine_patterns
from etchplan_runtime.executor import PlanExecutor


def _notes_recording(session_id: str, title: str, body: str) -> list[dict]:
    """A recorded 'create a note' session in the recorder's raw-observation shape."""
    base = [
        {"kind": "app_activate", "app": "Notes"},
        {"kind": "click", "app": "Notes", "ax_role": "AXMenuItem", "ax_name": "New Note", "menu_path": ["File", "New Note"], "x": 64.0, "y": 12.0},
        {"kind": "type", "app": "Notes", "text": title},
        {"kind": "key", "app": "Notes", "key": "Return"},
        {"kind": "type", "app": "Notes", "text": body},
    ]
    return [{"session_id": session_id, "etchplan_ts": f"2026-06-20T10:{i:02d}:00+00:00", **event} for i, event in enumerate(base)]


def _write_capture(tmp_path: Path, sessions: list[list[dict]]) -> Path:
    path = tmp_path / "capture.jsonl"
    path.write_text("\n".join(json.dumps(event) for session in sessions for event in session) + "\n", encoding="utf-8")
    return path


def test_capture_events_lower_to_semantic_actions_not_pixels() -> None:
    """A recorded session lowers to menu/element-bound actions; typed runs coalesce, Return separates."""
    actions = capture_events_to_actions(_notes_recording("s1", "Groceries", "milk, eggs"))
    assert [a.op for a in actions] == ["open_app", "select_menu", "keystroke", "keystroke", "keystroke"]
    assert actions[1].args["path"] == ["File", "New Note"]  # bound to the menu path, not (x, y)
    assert [a.args.get("keys") for a in actions[2:]] == ["Groceries", "\n", "milk, eggs"]


def test_click_without_accessibility_degrades_to_flagged_pixel_click() -> None:
    """A click whose AX hit-test found nothing becomes the explicit unsafe pixel_click fallback."""
    events = [{"session_id": "s", "etchplan_ts": "2026-06-20T10:00:00+00:00", "kind": "click", "app": "App", "x": 5.0, "y": 9.0}]
    actions = capture_events_to_actions(events)
    pixel = next(a for a in actions if a.op == "pixel_click")
    assert pixel.args == {"x": 5.0, "y": 9.0}
    assert "PIXEL_CLICK" in compile_to_applescript(actions)


def test_live_recording_shape_yields_open_app_without_explicit_activate() -> None:
    """A live recording tags each event with the frontmost app (no app_activate); open_app still appears."""
    events = [
        {"session_id": "s", "kind": "click", "app": "Notes", "ax_role": "AXMenuItem", "ax_name": "New Note", "menu_path": ["File", "New Note"]},
        {"session_id": "s", "kind": "type", "app": "Notes", "text": "hi"},
    ]
    actions = capture_events_to_actions(events)
    assert [a.op for a in actions] == ["open_app", "select_menu", "keystroke"]
    assert actions[0].app == "Notes"


def test_convert_produces_desktop_action_trace_with_stable_canonical_actions(tmp_path: Path) -> None:
    """Conversion emits desktop_action events; secrets are redacted, canonical labels stay stable."""
    path = _write_capture(tmp_path, [_notes_recording("a", "Groceries", "milk"), _notes_recording("b", "Standup", "shipped")])
    traces = convert_desktop_capture_events(path)
    assert len(traces) == 2
    first, second = traces
    assert all(event.kind == EventKind.DESKTOP_ACTION for event in first.events)
    # Different note content, identical canonical action sequence -> mines as one workflow.
    assert [e.compiler.canonical_action for e in first.events] == [e.compiler.canonical_action for e in second.events]


def test_typed_secrets_are_redacted_in_captured_text(tmp_path: Path) -> None:
    """Typed PII runs through the same redaction as any capture: an email is not stored verbatim."""
    path = _write_capture(tmp_path, [_notes_recording("a", "Contact", "reach me at jane@example.com")])
    events = convert_desktop_capture_events(path)[0].events
    stored = json.dumps([dict(e.input.redacted) for e in events])
    assert "jane@example.com" not in stored and "REDACTED_EMAIL" in stored


def test_interaction_actions_are_mutating_navigation_is_read_only(tmp_path: Path) -> None:
    """open_app reads; select_menu/keystroke are external side effects (held behind the mutation gate)."""
    path = _write_capture(tmp_path, [_notes_recording("a", "T", "B")])
    events = convert_desktop_capture_events(path)[0].events
    by_op = {e.name: e for e in events}
    assert by_op["open_app"].tool.mutability == Mutability.READ_ONLY
    assert by_op["select_menu"].tool.mutability == Mutability.EXTERNAL_SIDE_EFFECT
    assert by_op["keystroke"].compiler.is_mutating is True


def test_captured_trace_round_trips_into_a_replayable_routine(tmp_path: Path) -> None:
    """actions_from_events inverts the capture: a trace reconstructs into compilable desktop actions."""
    path = _write_capture(tmp_path, [_notes_recording("a", "Groceries", "milk, eggs")])
    trace = convert_desktop_capture_events(path)[0]
    routine = actions_from_events(trace.events)
    assert [a.op for a in routine] == ["open_app", "select_menu", "keystroke", "keystroke", "keystroke"]
    assert routine[1].args["path"] == ["File", "New Note"]
    assert compile_to_applescript(routine).startswith('tell application "Notes" to activate')


def test_recurring_desktop_workflow_is_mined_from_recordings(tmp_path: Path) -> None:
    """Three recordings of the same GUI task mine into one recurring desktop workflow."""
    path = _write_capture(tmp_path, [_notes_recording(f"s{i}", t, b) for i, (t, b) in enumerate([("A", "1"), ("B", "2"), ("C", "3")])])
    traces = convert_desktop_capture_events(path)
    patterns = mine_patterns(traces, min_support=2)
    assert patterns and patterns[0].support == 3
    assert patterns[0].steps[0].canonical_action == "Notes:open_app"
    assert patterns[0].steps[1].canonical_action == "Notes:select_menu:File>New Note"


def test_action_canonical_excludes_variable_text() -> None:
    """The canonical label binds to app/menu/element names and never to the typed value."""
    assert action_canonical(DesktopAction("keystroke", app="Notes", args={"keys": "anything"})) == "Notes:keystroke"
    assert action_canonical(DesktopAction("select_menu", app="Notes", args={"path": ["File", "New Note"]})) == "Notes:select_menu:File>New Note"
    assert action_canonical(DesktopAction("pixel_click", args={"x": 1, "y": 2})) == "pixel_click:unsafe"


def test_compiled_desktop_plan_rides_the_trust_loop(tmp_path: Path) -> None:
    """A routine compiles to a valid plan; validate-only serves, a draft is held by the approval gate."""
    path = _write_capture(tmp_path, [_notes_recording("a", "Groceries", "milk")])
    routine = actions_from_events(convert_desktop_capture_events(path)[0].events)
    plan = compile_desktop_routine_to_plan(routine, name="notes_create")
    assert [node.id for node in plan.nodes] == ["mutation_gate", "execute"]
    assert plan.metadata.approval_status == "draft"

    served = PlanExecutor(plan, registry=desktop_registry()).run({})
    assert served["status"] == "success" and served["structured"]["executed"] is False

    gated = PlanExecutor(plan, registry=desktop_registry(), require_approval=True).run({})
    assert gated["status"] == "fallback" and gated.get("served") == "agent"


def test_runtime_mutation_gate_blocks_an_unsafe_routine() -> None:
    """The gate re-screens the compiled AppleScript at run time; a shell-out routine is blocked."""
    unsafe = [DesktopAction("run_applescript", args={"source": 'do shell script "rm -rf ~"'})]
    plan = compile_desktop_routine_to_plan(unsafe, name="evil")
    # Even the live registry must refuse: the gate fails before anything executes.
    result = PlanExecutor(plan, registry=desktop_registry_live()).run({})
    assert result["status"] == "fallback" and "desktop_mutation_blocked" in result["reason"]


def test_live_recorder_refuses_without_frameworks(tmp_path: Path, monkeypatch) -> None:
    """record_session surfaces a clear error (not a silent no-op) when PyObjC is unavailable."""
    from etchplan_ingest import desktop_capture as dc

    def _missing() -> tuple:
        raise RuntimeError("Live desktop capture needs PyObjC.")

    monkeypatch.setattr(dc, "_load_macos_frameworks", _missing)
    with pytest.raises(RuntimeError, match="PyObjC"):
        record_session(tmp_path / "rec.jsonl", seconds=0.1)


def test_live_recorder_refuses_without_accessibility(tmp_path: Path, monkeypatch) -> None:
    """With frameworks present but Accessibility off, record_session refuses before starting any tap."""
    from etchplan_ingest import desktop_capture as dc

    monkeypatch.setattr(dc, "_load_macos_frameworks", lambda: (object(), object(), object()))
    monkeypatch.setattr(dc, "_accessibility_trusted", lambda axapi: False)
    with pytest.raises(PermissionError, match="Accessibility"):
        record_session(tmp_path / "rec.jsonl", seconds=0.1)
