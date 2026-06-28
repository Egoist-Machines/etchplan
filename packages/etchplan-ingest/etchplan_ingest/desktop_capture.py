# SPDX-License-Identifier: Apache-2.0
"""Capture real macOS GUI sessions into desktop-IR action traces.

This is the desktop analog of the agent-harness hook adapters (``claude_code_hook`` and friends):
a recorder writes one raw observation per line to a JSONL file, and a pure converter groups those
observations into normalized per-session traces that mine and compile like any other capture. Until
now the desktop corpus was authored; this closes the loop so recurring GUI work can be mined from
real usage.

The recorder binds every click to the **accessibility element under the cursor** (its role, name, and
menu path) rather than to pixel coordinates, then the converter lowers those into semantic desktop-IR
actions. Binding to element names, not pixels, is what makes the mined routine deterministic on replay,
the same reason structured browser actions compile but raw vision-to-click does not. A click whose
accessibility hit-test fails degrades to a flagged ``pixel_click`` (the unsafe last resort), so a
recording never silently fabricates a semantic binding it could not observe.

Raw capture event contract (one JSON object per line):

    {"session_id": str, "etchplan_ts": iso8601, "kind": ...}

``kind`` is one of:

- ``app_activate`` ``{app}``                              the frontmost app changed
- ``click``        ``{app, ax_role, ax_name, menu_path, x, y}``  a click, resolved to an AX element
- ``type``         ``{app, text}``                        a run of typed characters
- ``key``          ``{app, key}``                         a single named key (``Return``/``Tab``/...)

``x``/``y`` are recorded for provenance and debugging only; replay binds to ``ax_role``/``ax_name``/
``menu_path``, never to pixels.

The live recorder (``record_session``) needs PyObjC and macOS Accessibility permission, so it is an
optional, gated extra; the converter is pure Python and is what tests and the example pipeline exercise.
"""

from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path
from typing import Any

from etchplan_actions.desktop_ir import DesktopAction, action_to_event
from etchplan_core.schemas.trace import Trace

from etchplan_ingest.hook_common import event_ts
from etchplan_ingest.normalizer import normalize_trace

# Named keys that carry a typed effect, mapped to the characters a ``keystroke`` action sends.
KEY_TO_KEYS = {"Return": "\n", "Enter": "\n", "Tab": "\t", "Space": " "}


def capture_events_to_actions(events: list[dict[str, Any]]) -> list[DesktopAction]:
    """Lower a session's raw capture observations into a desktop-IR routine (pure, no macOS needed).

    An ``open_app`` is emitted whenever the frontmost app changes (whether signalled by an explicit
    ``app_activate`` or just carried on the next click/type), so a live recording, which tags every
    observation with the frontmost app, yields the same routine shape as an authored one. Consecutive
    ``type`` runs coalesce into one ``keystroke``; a named ``key`` (Return/Tab) flushes that run and
    becomes its own ``keystroke`` so logical fields stay separate; a ``click`` becomes ``select_menu``
    (with a menu path), ``click_ax`` (a named element), or a flagged ``pixel_click`` (no AX observed).
    """
    actions: list[DesktopAction] = []
    current_app: str | None = None
    pending_text: list[str] = []

    def flush_text() -> None:
        if pending_text:
            actions.append(DesktopAction("keystroke", app=current_app, args={"keys": "".join(pending_text)}))
            pending_text.clear()

    def ensure_app(app: str | None) -> None:
        nonlocal current_app
        if app and app != current_app:
            flush_text()
            actions.append(DesktopAction("open_app", app=app))
            current_app = app

    for event in events:
        kind = event.get("kind")
        app = event.get("app")
        if kind == "app_activate":
            ensure_app(app)
        elif kind == "type" and event.get("text"):
            ensure_app(app)
            pending_text.append(str(event["text"]))
        elif kind == "key":
            keys = KEY_TO_KEYS.get(str(event.get("key", "")))
            if keys is not None:  # non-text named keys (arrows, modifiers) carry no replayable keystroke
                ensure_app(app)
                flush_text()
                actions.append(DesktopAction("keystroke", app=app, args={"keys": keys}))
        elif kind == "click":
            ensure_app(app)
            flush_text()
            actions.append(_click_to_action(event))
    flush_text()
    return actions


def _click_to_action(event: dict[str, Any]) -> DesktopAction:
    """Map one resolved click to a semantic action, falling back to pixel_click when AX is absent."""
    app = event.get("app")
    menu_path = event.get("menu_path") or []
    if menu_path:
        return DesktopAction("select_menu", app=app, args={"path": list(menu_path)})
    name = event.get("ax_name")
    if name:
        return DesktopAction("click_ax", app=app, args={"role": event.get("ax_role") or "button", "name": name})
    return DesktopAction("pixel_click", app=app, args={"x": event.get("x"), "y": event.get("y")})


def traces_from_capture_events(events: list[dict[str, Any]], app_id: str = "macos_desktop", source: str = "desktop_capture") -> list[Trace]:
    """Group raw capture observations by session and return one normalized desktop_action trace each.

    Each session's observations lower to a desktop-IR routine (``capture_events_to_actions``), and each
    action becomes a ``desktop_action`` event whose canonical label binds to app/menu/element names and
    whose typed text is redacted and slotted, so sessions mine into recurring workflows and round-trip
    back into a replayable routine. This is the in-memory entry point shared by the file reader and the
    agent computer-use hook.
    """
    sessions: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for event in events:
        sessions[str(event.get("session_id") or "unknown_session")].append(event)
    traces = []
    for session_id, session_events in sorted(sessions.items()):
        raw = _session_to_raw_trace(session_id, session_events, app_id)
        if raw is not None:
            traces.append(normalize_trace(raw, source=source))
    return traces


def convert_desktop_capture_events(path: Path, app_id: str = "macos_desktop") -> list[Trace]:
    """Read a raw desktop-capture JSONL file and return one normalized trace per recorded session."""
    events: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return traces_from_capture_events(events, app_id=app_id)


def _session_to_raw_trace(session_id: str, events: list[dict[str, Any]], app_id: str) -> dict[str, Any] | None:
    """Build one raw trace dict from a recorded session's capture observations."""
    actions = capture_events_to_actions(events)
    if not actions:
        return None
    timestamps = sorted(str(event_ts(event)) for event in events if event_ts(event))
    apps = [action.app for action in actions if action.app]
    primary = apps[0] if apps else "desktop"
    steps = [action_to_event(action, index, timestamp=timestamps[index] if index < len(timestamps) else None) for index, action in enumerate(actions)]
    return {
        "trace_id": f"dc_{session_id[:24]}",
        "tenant_id": "tenant_local",
        "app_id": app_id,
        "workflow_hint": f"desktop_{primary.lower().replace(' ', '_')}",
        "started_at": timestamps[0] if timestamps else None,
        "ended_at": timestamps[-1] if timestamps else None,
        "status": "success",
        "outcome": {
            "label": "gui_session_unverified",
            "score": 0.5,
            "human_escalated": False,
        },
        "events": steps,
        "metadata": {
            "session_id": session_id,
            "outcome_basis": "no_task_oracle_for_gui_capture",
            "primary_app": primary,
            "action_count": len(actions),
        },
    }


# ---------------------------------------------------------------------------------------------------
# Live recorder (macOS only; PyObjC + Accessibility permission). Imported lazily so this module stays
# importable, and the pure converter above stays testable, on any platform.
# ---------------------------------------------------------------------------------------------------

_AX_ROLE = "AXRole"
_AX_TITLE = "AXTitle"
_AX_DESCRIPTION = "AXDescription"
_AX_PARENT = "AXParent"
_MENU_ROLES = {"AXMenuItem", "AXMenuBarItem"}


def record_session(out_path: Path, seconds: float = 30.0, session_id: str | None = None) -> dict[str, Any]:
    """Record a live macOS GUI session to a raw-capture JSONL file (appends), for ``seconds``.

    Taps mouse-down and key-down system-wide; resolves each click to the accessibility element under
    the cursor (role, name, menu path) so the recording binds to element names, not pixels. Requires
    PyObjC and macOS Accessibility permission for the app running this process (System Settings >
    Privacy & Security > Accessibility); raises a clear error if either is missing. Live input capture
    is invasive, so this is opt-in and never runs as part of import, conversion, or tests.
    """
    quartz, appkit, axapi = _load_macos_frameworks()
    if not _accessibility_trusted(axapi):
        raise PermissionError(
            "macOS Accessibility permission is required to record GUI sessions. Grant it to the app "
            "running etch under System Settings > Privacy & Security > Accessibility, then retry. "
            "Confirm with `etch desktop check --execute`."
        )
    import time

    session = session_id or f"rec_{int(time.time())}"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    handle = out_path.open("a", encoding="utf-8")
    recorder = _LiveRecorder(quartz, appkit, axapi, handle, session)
    try:
        recorder.run(seconds)
    finally:
        handle.close()
    return {"session_id": session, "events": recorder.count, "path": str(out_path)}


def _load_macos_frameworks() -> tuple[Any, Any, Any]:
    """Import the PyObjC frameworks the recorder needs, with an actionable error when unavailable."""
    try:
        import AppKit  # type: ignore[import-not-found]
        import ApplicationServices  # type: ignore[import-not-found]
        import Quartz  # type: ignore[import-not-found]
    except ImportError as exc:  # pragma: no cover - exercised only on a configured Mac
        raise RuntimeError(
            "Live desktop capture needs PyObjC. Install the optional extra: `uv pip install "
            "'etchplan[desktop]'` (or pyobjc-framework-Quartz, pyobjc-framework-Cocoa, "
            "pyobjc-framework-ApplicationServices). The capture converter works without it."
        ) from exc
    return Quartz, AppKit, ApplicationServices


def _accessibility_trusted(axapi: Any) -> bool:
    """Return whether this process is trusted for the Accessibility API (AX hit-testing)."""
    try:
        return bool(axapi.AXIsProcessTrusted())
    except Exception:  # pragma: no cover - defensive; treat any probe failure as untrusted
        return False


class _LiveRecorder:  # pragma: no cover - requires a live Mac session with Accessibility granted
    """Quartz event tap that lowers raw input into the capture-event contract, bound to AX names."""

    def __init__(self, quartz: Any, appkit: Any, axapi: Any, handle: Any, session_id: str) -> None:
        self.quartz = quartz
        self.appkit = appkit
        self.axapi = axapi
        self.handle = handle
        self.session_id = session_id
        self.count = 0
        self._last_app: str | None = None
        self._systemwide = axapi.AXUIElementCreateSystemWide()

    def run(self, seconds: float) -> None:
        """Install the tap and pump the run loop until the duration elapses."""
        quartz = self.quartz
        mask = quartz.CGEventMaskBit(quartz.kCGEventLeftMouseDown) | quartz.CGEventMaskBit(quartz.kCGEventKeyDown)
        tap = quartz.CGEventTapCreate(
            quartz.kCGSessionEventTap,
            quartz.kCGHeadInsertEventTap,
            quartz.kCGEventTapOptionListenOnly,
            mask,
            self._on_event,
            None,
        )
        if not tap:
            raise PermissionError("could not create a CGEventTap (grant Input Monitoring / Accessibility and retry)")
        source = quartz.CFMachPortCreateRunLoopSource(None, tap, 0)
        loop = quartz.CFRunLoopGetCurrent()
        quartz.CFRunLoopAddSource(loop, source, quartz.kCFRunLoopCommonModes)
        quartz.CGEventTapEnable(tap, True)
        quartz.CFRunLoopRunInMode(quartz.kCFRunLoopDefaultMode, seconds, False)
        quartz.CGEventTapEnable(tap, False)

    def _on_event(self, proxy: Any, event_type: Any, event: Any, refcon: Any) -> Any:
        """Event-tap callback: emit one capture observation per click or typed key."""
        try:
            if event_type == self.quartz.kCGEventKeyDown:
                self._on_key(event)
            elif event_type == self.quartz.kCGEventLeftMouseDown:
                self._on_click(event)
        except Exception:
            pass  # never let a callback exception kill the tap mid-recording
        return event

    def _frontmost_app(self) -> str | None:
        app = self.appkit.NSWorkspace.sharedWorkspace().frontmostApplication()
        return app.localizedName() if app is not None else None

    def _note_app(self, app: str | None) -> None:
        """Emit an app_activate when the frontmost app changes, so app switches are recorded too."""
        if app and app != self._last_app:
            self._emit({"kind": "app_activate", "app": app})
            self._last_app = app

    def _on_key(self, event: Any) -> None:
        ns_event = self.appkit.NSEvent.eventWithCGEvent_(event)
        app = self._frontmost_app()
        self._note_app(app)
        special = {36: "Return", 48: "Tab", 49: "Space"}.get(int(ns_event.keyCode()))
        if special is not None:
            self._emit({"kind": "key", "app": app, "key": special})
            return
        text = ns_event.characters()
        if text:
            self._emit({"kind": "type", "app": app, "text": str(text)})

    def _on_click(self, event: Any) -> None:
        point = self.quartz.CGEventGetLocation(event)
        app = self._frontmost_app()
        self._note_app(app)
        role, name, menu_path = self._resolve_element(point)
        self._emit({
            "kind": "click",
            "app": app,
            "ax_role": role,
            "ax_name": name,
            "menu_path": menu_path,
            "x": round(point.x, 1),
            "y": round(point.y, 1),
        })

    def _resolve_element(self, point: Any) -> tuple[str | None, str | None, list[str]]:
        """Hit-test the accessibility element under a point; return its role, name, and menu path."""
        err, element = self.axapi.AXUIElementCopyElementAtPosition(self._systemwide, point.x, point.y, None)
        if err != 0 or element is None:
            return None, None, []
        role = self._attr(element, _AX_ROLE)
        name = self._attr(element, _AX_TITLE) or self._attr(element, _AX_DESCRIPTION)
        menu_path = self._menu_path(element) if role in _MENU_ROLES else []
        return role, name, menu_path

    def _menu_path(self, element: Any) -> list[str]:
        """Walk menu-item ancestors to recover a File > New Note style path (top-level first)."""
        path: list[str] = []
        current = element
        for _ in range(8):  # bounded ascent through the menu hierarchy
            if current is None:
                break
            role = self._attr(current, _AX_ROLE)
            if role not in _MENU_ROLES:
                break
            title = self._attr(current, _AX_TITLE)
            if title:
                path.append(title)
            _, current = self.axapi.AXUIElementCopyAttributeValue(current, _AX_PARENT, None)
        return list(reversed(path))

    def _attr(self, element: Any, attribute: str) -> str | None:
        err, value = self.axapi.AXUIElementCopyAttributeValue(element, attribute, None)
        if err != 0 or value is None:
            return None
        return str(value)

    def _emit(self, event: dict[str, Any]) -> None:
        import datetime

        event = {"session_id": self.session_id, "etchplan_ts": datetime.datetime.now(datetime.UTC).isoformat(), **event}
        self.handle.write(json.dumps(event, default=str) + "\n")
        self.handle.flush()
        self.count += 1
