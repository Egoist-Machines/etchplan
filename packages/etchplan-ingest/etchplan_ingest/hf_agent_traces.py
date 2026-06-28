# SPDX-License-Identifier: Apache-2.0
"""Ingest public HuggingFace agent-trace datasets into normalized Etchplan traces.

Etchplan's wedge is mining repeated workflows from agent traces. Beyond the live capture hooks, it can
ingest the growing body of public agent-trajectory datasets (huggingface.co/datasets tagged
``format:agent-traces``). This module converts SWE-agent-style conversation trajectories (a list of
``{role, text}`` messages whose ``ai`` turns each end in a fenced command) into traces: one tool_call
event per agent action (tool = the command's leading token), classified for mutability by the shared
heuristic. Args and outputs are dropped (only the tool skeleton is kept), and ``normalize_trace`` applies
redaction plus slotting, so nothing sensitive is retained.
"""

from __future__ import annotations

import json
import re
from typing import Any

from etchplan_core.schemas.trace import Trace

from etchplan_ingest.hook_common import build_raw_trace, build_tool_step, classify_mutability
from etchplan_ingest.normalizer import normalize_trace

_FENCE = re.compile(r"```(?:bash|sh|python|json)?\s*\n?(.*?)```", re.DOTALL)


def extract_action(ai_text: str) -> str | None:
    """Return the tool/command token from an agent turn: the first token of its last fenced block."""
    blocks = _FENCE.findall(ai_text or "")
    if not blocks:
        return None
    first_line = next((line for line in blocks[-1].strip().splitlines() if line.strip()), "")
    token = first_line.strip().split()[0] if first_line.strip() else ""
    # Strip a leading path (so /usr/bin/python becomes python) and trailing punctuation.
    token = token.split("/")[-1].strip("`'\":;()")
    return token or None


def swe_agent_row_to_trace(row: dict[str, Any], index: int) -> Trace | None:
    """Convert one SWE-agent-style row (``trajectory`` plus ``exit_status``) into a normalized Trace."""
    trajectory = row.get("trajectory") or []
    actions = [extract_action(step.get("text")) for step in trajectory if step.get("role") == "ai"]
    actions = [a for a in actions if a]
    if not actions:
        return None
    steps = [
        build_tool_step(name=action, namespace="swe_agent", tool_input={}, response=None, timestamp=None, index=i, mutability=classify_mutability(action))
        for i, action in enumerate(actions)
    ]
    exit_status = str(row.get("exit_status") or "")
    submitted = "submit" in exit_status.lower()
    raw = build_raw_trace(
        # Suffix the row index: public datasets (e.g. nebius/SWE-agent-trajectories) reuse instance_id
        # across rollouts, so an instance_id-only id collides across rows. Mirrors convert_sharegpt_rows.
        trace_id=f"hf_swe_{str(row.get('instance_id') or index)[:28]}_{index}",
        app_id="swe_agent",
        workflow_hint="swe_agent_swebench",
        session_id=str(row.get("instance_id") or index),
        timestamps=[],
        session_ended=submitted,
        steps=steps,
        extra_metadata={"source_dataset": "hf:agent-traces", "exit_status": exit_status[:60], "outcome_basis": "exit_status_not_a_solve_oracle"},
    )
    # No verified solve oracle (exit_status is not "solved"), so keep the outcome explicitly unverified.
    raw["outcome"] = {"label": "submitted_unverified" if submitted else "incomplete_unverified", "score": 0.5 if submitted else 0.3, "human_escalated": False}
    return normalize_trace(raw, source="hf_swe_agent")


def convert_swe_agent_rows(rows: list[dict[str, Any]]) -> list[Trace]:
    """Convert a list of SWE-agent dataset rows into normalized traces (skipping action-less rows)."""
    traces = []
    for index, row in enumerate(rows):
        trace = swe_agent_row_to_trace(row, index)
        if trace is not None:
            traces.append(trace)
    return traces


# ShareGPT / terminal-bench style ({conversations: [{role, content}]}, content may be JSON).

_BASH_WRAP = re.compile(r"^bash\s+-l?c\s+(['\"])(.*)$", re.DOTALL)


def _turn_role(msg: dict[str, Any]) -> str:
    return str(msg.get("role") or msg.get("from") or "")


def _turn_content(msg: dict[str, Any]) -> Any:
    return msg.get("content") if msg.get("content") is not None else msg.get("value")


def _cmd_token(keystrokes: str) -> str | None:
    """Meaningful tool token from a shell keystroke, unwrapping a ``bash -lc '...'`` wrapper."""
    text = (keystrokes or "").strip()
    wrap = _BASH_WRAP.match(text)
    if wrap:
        text = wrap.group(2).strip()
    text = text.lstrip("({ \t")
    parts = text.split()
    if not parts:
        return None
    token = parts[0].strip("`'\";|&()")
    return (token.split("/")[-1] or None) if token else None


def actions_from_assistant(content: Any) -> list[str]:
    """Tool tokens in one assistant turn: JSON ``commands[].keystrokes``, else a fenced command."""
    obj: Any = None
    try:
        obj = json.loads(content) if isinstance(content, str) else content
    except (ValueError, TypeError):
        obj = None
    if isinstance(obj, dict) and isinstance(obj.get("commands"), list):
        tokens = []
        for cmd in obj["commands"]:
            keystrokes = cmd.get("keystrokes") if isinstance(cmd, dict) else (cmd if isinstance(cmd, str) else "")
            token = _cmd_token(keystrokes)
            if token:
                tokens.append(token)
        return tokens
    action = extract_action(content if isinstance(content, str) else "")
    return [action] if action else []


def convert_sharegpt_rows(rows: list[dict[str, Any]], app_id: str = "terminal_agent", workflow_hint: str = "terminal_agent") -> list[Trace]:
    """Convert ShareGPT/terminal-bench-style rows ({conversations: [{role, content}]}) into traces."""
    traces = []
    for index, row in enumerate(rows):
        actions: list[str] = []
        ended = False
        for msg in row.get("conversations") or []:
            if _turn_role(msg) not in ("assistant", "gpt"):
                continue
            content = _turn_content(msg)
            actions.extend(actions_from_assistant(content))
            try:
                obj = json.loads(content) if isinstance(content, str) else content
                if isinstance(obj, dict) and (obj.get("task_complete") or obj.get("is_task_complete")):
                    ended = True
            except (ValueError, TypeError):
                pass
        if not actions:
            continue
        steps = [build_tool_step(name=a, namespace=app_id, tool_input={}, response=None, timestamp=None, index=i, mutability=classify_mutability(a)) for i, a in enumerate(actions)]
        raw = build_raw_trace(
            trace_id=f"hf_{app_id}_{str(row.get('run_id') or row.get('task') or index)[:20]}_{index}",
            app_id=app_id,
            workflow_hint=workflow_hint,
            session_id=str(row.get("run_id") or index),
            timestamps=[],
            session_ended=ended,
            steps=steps,
            extra_metadata={"source_dataset": "hf:agent-traces", "outcome_basis": "task_complete_flag_not_a_verified_solve"},
        )
        raw["outcome"] = {"label": "task_complete_unverified" if ended else "incomplete_unverified", "score": 0.5 if ended else 0.3, "human_escalated": False}
        traces.append(normalize_trace(raw, source="hf_sharegpt"))
    return traces
