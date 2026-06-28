# SPDX-License-Identifier: Apache-2.0
"""Capture an AGENT's computer-use tool calls into traces, the product path for compiling computer use.

Unlike the human event-tap recorder, an agent issues SEMANTIC actions (click the element named X,
navigate to a URL, type Y), so capture is a hook on the agent's computer-use tool calls, the same shape
as the Claude Code tool-call hook. Two adapters are provided:

- ``claude_in_chrome``: semantic browser tool calls (navigate / click an element / type / fill) become
  ``browser_action`` traces. Element identity comes from the call, so there is no pixel fallback; these
  mine like any other capture today, and live browser replay (re-issuing the calls) is the next step.
- ``computer_tool``: the coordinate-based ``computer`` tool (click at x,y read off a screenshot) becomes
  ``desktop_action`` traces that ride the full desktop replay pipeline. A coordinate without a resolved
  element degrades to a flagged ``pixel_click``, the honest cost of pixel control, binding to a stable
  element name there still needs accessibility grounding at capture time.

Both adapters accept a list of tool-call records (each ``{"tool"/"action": ..., ...}``), optionally
tagged with a ``session_id`` so distinct task instances mine as separate traces.
"""

from __future__ import annotations

from typing import Any

from etchplan_actions.browser_ir import BrowserAction, action_to_event, browser_action_canonical
from etchplan_core.schemas.trace import Trace

from etchplan_ingest.desktop_capture import traces_from_capture_events
from etchplan_ingest.normalizer import normalize_trace

# --- browser substrate (semantic agent web actions) -------------------------------------------------


def _claude_in_chrome_to_browser_actions(calls: list[dict[str, Any]]) -> list[BrowserAction]:
    """Map Claude-in-Chrome tool calls to BrowserActions, naming clicks from prior finds.

    ``find`` is a lookup, not an action: its query names the element the next ref-click targets. A
    ``computer`` left-click resolves its name from an explicit ``name``/``element``, else the last find.
    """
    actions: list[BrowserAction] = []
    last_find: str | None = None
    for call in calls:
        tool = str(call.get("tool") or call.get("name") or "")
        data = call.get("input") or call
        if tool == "navigate":
            actions.append(BrowserAction("navigate", {"url": data.get("url", "")}))
        elif tool == "find":
            last_find = data.get("query")
        elif tool == "form_input":
            actions.append(BrowserAction("fill", {"field": data.get("field") or data.get("name") or last_find or "", "value": data.get("value", "")}))
        elif tool == "computer":
            action = data.get("action")
            if action in {"left_click", "double_click"}:
                actions.append(BrowserAction("click", {"name": data.get("name") or data.get("element") or last_find or ""}))
                last_find = None
            elif action == "type":
                actions.append(BrowserAction("type", {"text": data.get("text", "")}))
            elif action == "key":
                actions.append(BrowserAction("key", {"key": data.get("text", "")}))
    return actions


def convert_claude_in_chrome_log(calls: list[dict[str, Any]], app_id: str = "agent_browser") -> list[Trace]:
    """Convert a Claude-in-Chrome agent tool-call log into normalized ``browser_action`` traces."""
    sessions: dict[str, list[dict[str, Any]]] = {}
    for call in calls:
        sessions.setdefault(str(call.get("session_id") or "agent_session"), []).append(call)
    traces: list[Trace] = []
    for session_id, session_calls in sorted(sessions.items()):
        actions = _claude_in_chrome_to_browser_actions(session_calls)
        if not actions:
            continue
        steps = [action_to_event(action, index) for index, action in enumerate(actions)]
        host = next((browser_action_canonical(a).split(":")[-1] for a in actions if a.op == "navigate"), "browser")
        traces.append(normalize_trace({
            "trace_id": f"acu_{session_id[:24]}",
            "tenant_id": "tenant_local",
            "app_id": app_id,
            "workflow_hint": f"browser_{host.replace('.', '_')}",
            "started_at": None,
            "ended_at": None,
            "status": "success",
            "outcome": {"label": "agent_computer_use_unverified", "score": 0.5, "human_escalated": False},
            "events": steps,
            "metadata": {"session_id": session_id, "substrate": "browser", "outcome_basis": "no_task_oracle_for_agent_capture"},
        }, source="agent_claude_in_chrome"))
    return traces


# --- desktop substrate (coordinate computer tool) ---------------------------------------------------

# Map the key names a computer tool emits to the named keys the desktop converter replays.
_SPECIAL_KEY = {"Return": "Return", "Enter": "Return", "KP_Enter": "Return", "Tab": "Tab", "space": "Space"}


def convert_computer_tool_log(calls: list[dict[str, Any]], app: str | None = None, app_id: str = "agent_desktop") -> list[Trace]:
    """Convert a standard coordinate ``computer`` tool log into ``desktop_action`` traces.

    Each call is mapped to the desktop capture contract and run through the desktop converter, so a
    coordinate click with no resolved element name becomes a flagged ``pixel_click`` (the honest pixel
    cost), while a click carrying a ``name``/``element`` binds to that accessibility name.
    """
    events: list[dict[str, Any]] = []
    for call in calls:
        data = call.get("input") or call
        action = str(data.get("action") or call.get("tool") or "")
        sid = str(call.get("session_id") or "agent_session")
        app_name = data.get("app") or app
        common = {"session_id": sid, "etchplan_ts": call.get("etchplan_ts"), "app": app_name}
        if action in {"left_click", "double_click", "right_click"}:
            coord = data.get("coordinate") or [None, None]
            events.append({**common, "kind": "click", "ax_role": data.get("role"), "ax_name": data.get("name") or data.get("element"), "menu_path": data.get("menu_path"), "x": coord[0], "y": coord[1]})
        elif action == "type":
            events.append({**common, "kind": "type", "text": data.get("text", "")})
        elif action == "key":
            mapped = _SPECIAL_KEY.get(str(data.get("text", "")))
            if mapped is not None:
                events.append({**common, "kind": "key", "key": mapped})
        # screenshot / wait / scroll / zoom are observations, not replayable actions: skipped.
    return traces_from_capture_events(events, app_id=app_id, source="agent_computer_tool")


def convert_agent_computer_use(calls: list[dict[str, Any]], adapter: str, app: str | None = None) -> list[Trace]:
    """Convert an agent computer-use tool-call log into traces via the named adapter.

    ``adapter`` is ``claude_in_chrome`` (semantic browser actions -> browser_action traces) or
    ``computer_tool`` (coordinate computer tool -> desktop_action traces).
    """
    if adapter == "claude_in_chrome":
        return convert_claude_in_chrome_log(calls)
    if adapter == "computer_tool":
        return convert_computer_tool_log(calls, app=app)
    raise ValueError(f"unknown agent computer-use adapter: {adapter!r} (use claude_in_chrome or computer_tool)")
