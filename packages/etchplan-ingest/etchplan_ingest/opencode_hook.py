# SPDX-License-Identifier: Apache-2.0
"""Convert opencode plugin event logs into normalized Etchplan traces.

opencode does not use stdin-command hooks; it has a TypeScript/JavaScript **plugin** system
(``tool.execute.before`` / ``tool.execute.after`` and session events). We ship a tiny plugin
(``OPENCODE_PLUGIN_TS``) that appends one normalized JSON line per completed tool call to
``~/.etchplan/hook_events_opencode.jsonl``. Because we define the plugin's output shape, this
converter reads it precisely (no tolerant guessing needed).

Install: write the plugin with ``etch hook install opencode`` and copy it into your opencode
plugin directory (``~/.config/opencode/plugin/`` or a project ``.opencode/plugin/``); verify the
hook names against current opencode plugin docs (https://opencode.ai/docs/plugins/).
"""

from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path
from typing import Any

from etchplan_core.schemas.trace import Trace

from etchplan_ingest.hook_common import build_raw_trace, build_tool_step, classify_mutability, event_ts
from etchplan_ingest.normalizer import normalize_trace

OPENCODE_PLUGIN_TS = """// Etchplan capture plugin for opencode.
// Appends one JSON line per completed tool call to ~/.etchplan/hook_events_opencode.jsonl.
// Copy to ~/.config/opencode/plugin/ (or a project .opencode/plugin/). Local-first: nothing leaves your machine.
import { appendFileSync, mkdirSync } from "node:fs"
import { homedir } from "node:os"
import { join } from "node:path"

const dir = join(homedir(), ".etchplan")
const file = join(dir, "hook_events_opencode.jsonl")

export const EtchplanCapture = async () => {
  mkdirSync(dir, { recursive: true })
  const write = (obj) => { try { appendFileSync(file, JSON.stringify(obj) + "\\n") } catch (_) {} }
  return {
    "tool.execute.after": async (input, output) => {
      write({
        session_id: input?.sessionID ?? input?.sessionId ?? "unknown_session",
        event: "tool.execute.after",
        tool: input?.tool,
        input: output?.args ?? input?.args ?? {},
        output: { title: output?.title, metadata: output?.metadata },
        etchplan_ts: new Date().toISOString(),
      })
    },
    event: async ({ event }) => {
      if (event?.type === "session.idle" || event?.type === "session.deleted") {
        write({ session_id: event?.properties?.sessionID ?? "unknown_session", event: event.type, etchplan_ts: new Date().toISOString() })
      }
    },
  }
}
"""


def convert_opencode_events(path: Path, capture_output_shape: bool = True) -> list[Trace]:
    """Read an opencode plugin JSONL file and return normalized per-session traces.

    ``capture_output_shape`` (the default) records redactable structured tool outputs (vs. a
    length+hash) so cross-step data-flow bindings can be learned from real sessions. Pass False
    to store only a length+hash (no output content).
    """
    sessions: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        sessions[str(event.get("session_id") or "unknown_session")].append(event)
    traces: list[Trace] = []
    for session_id, events in sorted(sessions.items()):
        tool_events = [event for event in events if event.get("tool")]
        if not tool_events:
            continue
        timestamps = sorted(str(event_ts(event)) for event in events if event_ts(event))
        session_ended = any(str(event.get("event", "")).startswith("session.") for event in events)
        steps = []
        for index, event in enumerate(tool_events):
            name = str(event.get("tool"))
            steps.append(build_tool_step(
                name=name,
                namespace="opencode",
                tool_input=event.get("input"),
                response=event.get("output"),
                timestamp=event_ts(event),
                index=index,
                mutability=classify_mutability(name),
                capture_output_shape=capture_output_shape,
            ))
        raw = build_raw_trace(
            trace_id=f"oc_{session_id[:24]}",
            app_id="opencode",
            workflow_hint="opencode_session",
            session_id=session_id,
            timestamps=timestamps,
            session_ended=session_ended,
            steps=steps,
            extra_metadata={"harness": "opencode"},
        )
        traces.append(normalize_trace(raw, source="opencode_plugin"))
    return traces
