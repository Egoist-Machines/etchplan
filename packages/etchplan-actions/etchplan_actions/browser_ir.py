# SPDX-License-Identifier: Apache-2.0
"""Browser-IR: the semantic action vocabulary for agent web computer-use, and its trace mapping.

The desktop analog (``desktop_ir``) lowers to AppleScript; the browser analog re-issues SEMANTIC actions
through a driver (navigate, click an element by name/role, type, fill, press a key). Binding to element
names and roles rather than pixels is what makes browser replay deterministic, and it sidesteps the
focus races that coordinate clicks hit. A routine is screened by ``browser_safety`` before replay and
rides the same fallback, audit, and approval story as plan execution.

This module owns the action shape and the action<->event mapping shared by the capture hook
(``etchplan_ingest.agent_capture``) and the replay path (``browser_registry``).
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

from etchplan_core.schemas.common import EventKind
from etchplan_core.schemas.trace import Event

BROWSER_OPS = {"navigate", "click", "type", "key", "fill", "select"}

# Conservative per-op mutability for the trace/mining layer: navigation reads, every interaction is an
# external side effect (it changes page/server state). Keeps captured browser work behind the gate.
BROWSER_OP_MUTABILITY = {
    "navigate": "read_only",
    "click": "external_side_effect",
    "type": "external_side_effect",
    "fill": "external_side_effect",
    "select": "external_side_effect",
    "key": "external_side_effect",
}

# Args fields carrying VARIABLE (per-call) content: they go in the event input so they are redacted and
# slotted and are excluded from the canonical action so instances with different content mine as one.
BROWSER_VARIABLE_KEYS = {"url", "text", "value"}


@dataclass
class BrowserAction:
    """One semantic browser action. ``op`` is one of ``BROWSER_OPS``; ``args`` carries op-specific
    fields (navigate url; click name/role; type text; fill field/value; key key)."""

    op: str
    args: dict[str, Any] = field(default_factory=dict)


def browser_action_canonical(action: BrowserAction) -> str:
    """Stable label for a browser action, excluding variable text so repeats fingerprint alike."""
    op, args = action.op, action.args
    if op == "navigate":
        return f"browser:navigate:{urlparse(str(args.get('url', ''))).netloc or '?'}"
    if op == "click":
        return f"browser:click:{args.get('name', '')}"
    if op == "fill":
        return f"browser:fill:{args.get('field', '')}"
    if op == "select":
        return f"browser:select:{args.get('field', '')}"
    if op == "key":
        return f"browser:key:{args.get('key', '')}"
    return "browser:type"


def action_to_event(action: BrowserAction, index: int, timestamp: str | None = None) -> dict[str, Any]:
    """Render one BrowserAction as a raw normalized-event dict (``kind=browser_action``).

    Variable fields (url, typed text, field values) go in ``input`` so the normalizer redacts and slots
    them; structural fields (element name/role, field, key) go in ``metadata`` for reconstruction. The
    inverse is ``actions_from_events``.
    """
    variable = {key: action.args[key] for key in BROWSER_VARIABLE_KEYS if key in action.args}
    structural = {key: value for key, value in action.args.items() if key not in BROWSER_VARIABLE_KEYS}
    return {
        "kind": "browser_action",
        "name": action.op,
        "canonical_action": browser_action_canonical(action),
        "event_index": index,
        "timestamp": timestamp,
        "input": variable,
        "tool": {"name": f"browser.{action.op}", "namespace": "browser", "mutability": BROWSER_OP_MUTABILITY.get(action.op, "external_side_effect"), "idempotency_supported": False},
        "metadata": {"op": action.op, "args": structural},
    }


def actions_from_events(events: Iterable[Event]) -> list[BrowserAction]:
    """Reconstruct a browser routine from normalized ``browser_action`` events (inverse of action_to_event).

    Structural fields come from event metadata, variable fields from the redacted/slotted input, so a
    captured or mined trace round-trips into a replayable routine. Variable fields read from a slotted
    trace are slot placeholders; bind them to concrete inputs before live replay.
    """
    actions: list[BrowserAction] = []
    for event in events:
        if event.kind != EventKind.BROWSER_ACTION:
            continue
        meta = event.metadata or {}
        args = dict(meta.get("args", {}))
        args.update(dict(event.input.redacted or {}))
        actions.append(BrowserAction(op=str(meta.get("op") or event.name), args=args))
    return actions
