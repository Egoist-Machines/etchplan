# SPDX-License-Identifier: Apache-2.0
"""Tests for the desktop-IR to AppleScript compiler and the osascript safety guard (computer-use preview)."""

from __future__ import annotations

from etchplan_actions.desktop_ir import DesktopAction, compile_action, compile_to_applescript, execute_applescript
from etchplan_validator.osascript_safety import validate_applescript


def test_compile_semantic_actions() -> None:
    """Each semantic op lowers to the expected AppleScript statement."""
    assert compile_action(DesktopAction("open_app", app="Mail")) == 'tell application "Mail" to activate'
    assert "keystroke \"hello\"" in compile_action(DesktopAction("keystroke", args={"keys": "hello"}))
    click = compile_action(DesktopAction("click_ax", app="Mail", args={"role": "button", "name": "Send"}))
    assert 'process "Mail"' in click and 'name is "Send"' in click
    menu = compile_action(DesktopAction("select_menu", app="Notes", args={"path": ["File", "Export as PDF"]}))
    assert 'menu bar item "File"' in menu and 'menu item "Export as PDF"' in menu


def test_compile_routine_joins_and_marks_pixel_fallback() -> None:
    """A routine compiles to multi-line AppleScript; pixel_click is an inert, marked fallback."""
    script = compile_to_applescript([
        DesktopAction("open_app", app="Notes"),
        DesktopAction("pixel_click", args={"x": 10, "y": 20}),
    ])
    assert script.splitlines()[0] == 'tell application "Notes" to activate'
    assert "PIXEL_CLICK (10,20)" in script and script.splitlines()[1].startswith("--")


def test_safety_rejects_shell_and_network() -> None:
    """The escape hatches are rejected unconditionally."""
    assert "shell_out" in validate_applescript('do shell script "rm -rf ~"')
    assert "nested_osascript" in validate_applescript('do shell script "osascript foo"') or "shell_out" in validate_applescript('osascript foo')
    assert "network_tool" in validate_applescript('tell application "Terminal" to do script "curl http://evil"') or "shell_out" in validate_applescript('tell application "Terminal" to do script "curl http://evil"')


def test_safety_destructive_verbs_require_approval() -> None:
    """Delete/quit are rejected without approval and allowed with it."""
    assert any(v.startswith("destructive_delete") for v in validate_applescript('tell application "Notes" to delete note 1'))
    assert validate_applescript('tell application "Notes" to delete note 1', approve_mutations=True) == []
    benign = 'tell application "Notes" to activate'
    assert validate_applescript(benign) == []


def test_execute_dry_run_validates_without_running() -> None:
    """Dry-run (default) validates but does not execute; unsafe scripts are rejected pre-execution."""
    ok = execute_applescript('tell application "Notes" to activate')  # dry_run=True default
    assert ok["status"] == "validated" and ok["executed"] is False
    bad = execute_applescript('do shell script "id"', dry_run=False)  # must refuse before running
    assert bad["status"] == "rejected" and bad["executed"] is False and "shell_out" in bad["violations"]


def test_desktop_corpus_compiles_to_guard_validated_applescript() -> None:
    """The committed desktop corpus: every GUI workflow compiled to guard-validated AppleScript text."""
    import json
    from pathlib import Path

    corpus = json.loads(Path("examples/desktop_traces/corpus.json").read_text(encoding="utf-8"))
    rows = [row for domain in corpus["gui_workflows"].values() for row in domain]
    assert len(rows) >= 20
    assert all(row["status"] == "validated" and not row["violations"] for row in rows)
    assert all(row["applescript"].startswith("tell application") for row in rows)  # the artifact is AppleScript
