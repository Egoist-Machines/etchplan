# SPDX-License-Identifier: Apache-2.0
"""Desktop-IR to AppleScript compiler (macOS computer-use compilation, design-partner preview).

A compiled desktop routine is a small, inspectable list of *semantic* actions, not pixel coordinates.
We lower scriptable-app actions to AppleScript (run via ``osascript``), preferring an app's scripting
dictionary; the Accessibility API (``System Events``) is the fallback for apps without one, and
``pixel_click`` is an explicit, unsafe last resort. Every compiled script is screened by
``etchplan_validator.osascript_safety`` before execution and runs behind the same fallback, audit, and
approval story as plan execution. This is the compile-from-repeated-work thesis applied to the desktop,
where the safety spine (gate plus audit) matters more because desktop actions are often irreversible.

Scope: a preview for the macOS computer-use segment, not the v1 surface. Live execution is gated.
"""

from __future__ import annotations

import subprocess
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from etchplan_core.schemas.common import EventKind
from etchplan_core.schemas.trace import Event
from etchplan_validator.osascript_safety import validate_applescript

DESKTOP_OPS = {"open_app", "activate_window", "select_menu", "click_ax", "set_text_ax", "keystroke", "run_applescript", "pixel_click"}

# Conservative per-op mutability for the trace/mining layer: navigation (open/activate) reads, every
# interaction is an external side effect (GUI changes are usually irreversible). pixel_click is the
# unsafe last resort. This keeps captured desktop work behind the mutation gate by default.
DESKTOP_OP_MUTABILITY = {
    "open_app": "read_only",
    "activate_window": "read_only",
    "select_menu": "external_side_effect",
    "click_ax": "external_side_effect",
    "set_text_ax": "external_side_effect",
    "keystroke": "external_side_effect",
    "run_applescript": "external_side_effect",
    "pixel_click": "external_side_effect",
}

# Args fields that carry VARIABLE (user-typed) content: they belong in the event input so they are
# redacted and slotted, and are excluded from the canonical action so instances with different text
# mine as one workflow. Everything else (menu path, AX role/name) is structural and identifies the action.
VARIABLE_ARG_KEYS = {"keys", "value"}


@dataclass
class DesktopAction:
    """One semantic desktop action. ``op`` is one of ``DESKTOP_OPS``; ``app`` is the target app
    (for AX/menu ops); ``args`` carries op-specific fields (menu path, AX role/name, text, keys)."""

    op: str
    app: str | None = None
    args: dict[str, Any] = field(default_factory=dict)


def _q(value: Any) -> str:
    """Render a value as an AppleScript double-quoted string literal."""
    return '"' + str(value).replace("\\", "\\\\").replace('"', '\\"') + '"'


def compile_action(action: DesktopAction) -> str:
    """Lower one DesktopAction to an AppleScript statement (semantic first, AX fallback)."""
    op, app, args = action.op, action.app, action.args
    if op == "open_app":
        return f"tell application {_q(app)} to activate"
    if op == "activate_window":
        return f'tell application "System Events" to tell process {_q(app)} to perform action "AXRaise" of (first window whose title contains {_q(args.get("title", ""))})'
    if op == "select_menu":
        path = list(args.get("path", []))
        if not path:
            raise ValueError("select_menu requires args.path (e.g. ['File','Export'])")
        # Click the top-level menu, then descend menu items by name.
        steps = [f"click menu bar item {_q(path[0])} of menu bar 1"]
        for item in path[1:]:
            steps.append(f"click menu item {_q(item)} of menu 1 of menu bar item {_q(path[0])} of menu bar 1")
        body = "\n    ".join(steps)
        return f'tell application "System Events" to tell process {_q(app)}\n    {body}\nend tell'
    if op == "click_ax":
        role, name = args.get("role", "button"), args.get("name", "")
        return f'tell application "System Events" to tell process {_q(app)} to click (first {role} whose name is {_q(name)})'
    if op == "set_text_ax":
        field_name, value = args.get("name", ""), args.get("value", "")
        return f'tell application "System Events" to tell process {_q(app)} to set value of (first text field whose name is {_q(field_name)}) to {_q(value)}'
    if op == "keystroke":
        return f'tell application "System Events" to keystroke {_q(args.get("keys", ""))}'
    if op == "run_applescript":
        return str(args.get("source", ""))
    if op == "pixel_click":
        return f'-- PIXEL_CLICK ({args.get("x")},{args.get("y")}) [unsafe fallback; requires approval]'
    raise ValueError(f"unknown desktop op: {op}")


def compile_to_applescript(actions: list[DesktopAction]) -> str:
    """Compile a desktop-IR routine into a single AppleScript source string."""
    return "\n".join(compile_action(action) for action in actions)


def action_canonical(action: DesktopAction) -> str:
    """Stable semantic label for a desktop action, excluding variable text so repeats fingerprint alike.

    Two ``notes_create`` runs with different note bodies share every label here (the body lives in the
    slotted input, not the label), so the miner recognizes them as one recurring workflow. The label
    binds to app + menu/element NAMES, never pixels, which is what makes the mined routine replayable.
    """
    op, app, args = action.op, action.app or "", action.args
    if op == "select_menu":
        return f"{app}:select_menu:" + ">".join(str(part) for part in args.get("path", []))
    if op == "click_ax":
        return f"{app}:click_ax:{args.get('role', 'button')}:{args.get('name', '')}"
    if op == "set_text_ax":
        return f"{app}:set_text_ax:{args.get('name', '')}"
    if op == "keystroke":
        return f"{app}:keystroke" if app else "keystroke"
    if op == "run_applescript":
        return "run_applescript"
    if op == "pixel_click":
        return "pixel_click:unsafe"
    return f"{app}:{op}" if app else op


def action_to_event(action: DesktopAction, index: int, timestamp: str | None = None) -> dict[str, Any]:
    """Render one DesktopAction as a raw normalized-event dict (``kind=desktop_action``).

    Variable fields (typed text, field values) go in ``input`` so the normalizer redacts and slots
    them; structural fields (op, app, menu path, AX role/name) go in ``metadata`` so the action can be
    reconstructed for replay. The inverse is ``actions_from_events``.
    """
    variable = {key: action.args[key] for key in VARIABLE_ARG_KEYS if key in action.args}
    structural = {key: value for key, value in action.args.items() if key not in VARIABLE_ARG_KEYS}
    return {
        "kind": "desktop_action",
        "name": action.op,
        "canonical_action": action_canonical(action),
        "event_index": index,
        "timestamp": timestamp,
        "input": variable,
        "tool": {
            "name": f"desktop.{action.op}",
            "namespace": "macos",
            "mutability": DESKTOP_OP_MUTABILITY.get(action.op, "external_side_effect"),
            "idempotency_supported": False,
        },
        "metadata": {"op": action.op, "app": action.app, "args": structural},
    }


def actions_from_events(events: Iterable[Event]) -> list[DesktopAction]:
    """Reconstruct a desktop routine (list of DesktopAction) from normalized desktop_action events.

    Inverse of ``action_to_event``: structural fields come from event metadata, variable fields from
    the redacted/slotted input, so a captured or mined trace round-trips into a replayable routine.
    Variable fields read from a slotted trace are slot placeholders; bind them to concrete inputs
    before live execution.
    """
    actions: list[DesktopAction] = []
    for event in events:
        if event.kind != EventKind.DESKTOP_ACTION:
            continue
        meta = event.metadata or {}
        args = dict(meta.get("args", {}))
        args.update(dict(event.input.redacted or {}))
        actions.append(DesktopAction(op=str(meta.get("op") or event.name), app=meta.get("app"), args=args))
    return actions


def execute_applescript(source: str, approve_mutations: bool = False, dry_run: bool = True) -> dict[str, Any]:
    """Validate then (optionally) run an AppleScript via ``osascript``.

    Refuses to execute if the safety screen flags the script (the caller falls back). ``dry_run``
    defaults to True: the script is compiled and validated but NOT executed. Live desktop execution
    must be explicitly opted into (and, for mutating verbs, ``approve_mutations``).
    """
    violations = validate_applescript(source, approve_mutations=approve_mutations)
    if violations:
        return {"status": "rejected", "violations": violations, "executed": False}
    if dry_run:
        return {"status": "validated", "violations": [], "executed": False}
    proc = subprocess.run(["osascript", "-e", source], capture_output=True, text=True, timeout=60)  # noqa: S603,S607
    return {"status": "executed" if proc.returncode == 0 else "error", "returncode": proc.returncode, "stdout": proc.stdout.strip()[:2000], "stderr": proc.stderr.strip()[:500], "executed": True}
