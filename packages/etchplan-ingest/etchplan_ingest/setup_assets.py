# SPDX-License-Identifier: Apache-2.0
"""Generated assets for one-time harness integration (``etch setup <harness>``).

Pure string/dict templating for the scripts and config that ``etch setup`` writes. The raw
*capture* hook/plugin lives in the per-harness modules (``claude_code_hook`` / ``codex_hook`` /
``opencode_hook``); this module adds the pieces that turn capture into a closed loop, a Claude
Code statusline, the session-end / turn-end auto-pipeline, the per-harness settings/config, and an
upgraded opencode plugin that also auto-ingests and toasts the savings line.

Kept free of environment lookups (the CLI resolves the ``etch`` command + paths and passes them in)
so every asset is unit-testable. Honest constraints baked in from the verified harness docs:
Claude Code does not show SessionEnd stdout (we write a file + OS notification); Codex has no
custom-command statusline (we use its Stop hook + a report file); opencode's plugin dir name and
``showToast`` shape vary by version (we install to both dir names / try both toast shapes).
"""

from __future__ import annotations

import json
from typing import Any


def statusline_script(etch_cmd: str, db: str) -> str:
    """Claude Code statusline: one line of money/time saved, refreshed per assistant message.

    Calls ``etch report --format statusline`` (a single SQLite read). Cadence is per-assistant-
    message with a 300ms debounce, not per keystroke, so the interpreter start-up is acceptable;
    optimize to a direct SQLite read later if needed. Ignores the session JSON on stdin.
    """
    return f"""#!/bin/sh
# Etchplan statusline for Claude Code, money/time saved this database.
exec {etch_cmd} report --db "{db}" --format statusline 2>/dev/null
"""


def claude_sessionend_script(etch_cmd: str, db: str) -> str:
    """SessionEnd auto-pipeline: refresh routines + persist a report + OS notification.

    Claude Code does NOT surface SessionEnd stdout, so the report is written to a file and an OS
    notification is fired; the live statusline and ``etch report`` are the visible surfaces.
    """
    return f"""#!/bin/sh
# Etchplan SessionEnd auto-pipeline (Claude Code does not show SessionEnd stdout).
{etch_cmd} ingest --harness claude-code --db "{db}" --report-format terminal > "$HOME/.etchplan/last-session-report.txt" 2>&1 || true
{etch_cmd} report --db "{db}" --format notify --open >/dev/null 2>&1 || true
"""


def codex_stop_script(etch_cmd: str, db: str) -> str:
    """Codex Stop (turn-end) auto-pipeline: refresh routines + persist a report file."""
    return f"""#!/bin/sh
# Etchplan Stop auto-pipeline for Codex.
{etch_cmd} ingest --harness codex --db "{db}" --report-format terminal > "$HOME/.etchplan/last-session-report-codex.txt" 2>&1 || true
"""


def serve_hook_script(etch_cmd: str, plan_path: str, registry: str, harness: str, db: str, enforce: bool, match_tool: str | None) -> str:
    """A PreToolUse serve hook (Claude Code / Codex) that consults ``etch serve`` for one routine."""
    parts = [etch_cmd, "serve", f'"{plan_path}"', "--registry", f'"{registry}"', "--harness", harness, "--db", f'"{db}"']
    if enforce:
        parts.append("--enforce")
    if match_tool:
        parts += ["--match-tool", f'"{match_tool}"']
    mode = "ENFORCE (blocks the tool + serves the answer)" if enforce else "advise-only (the tool still runs)"
    return f"""#!/bin/sh
# Etchplan live-serve hook ({mode}). Reads the PreToolUse event on stdin; only an APPROVED routine acts.
exec {' '.join(parts)}
"""


def claude_setup_settings(capture_script: str, sessionend_script: str, statusline_script_path: str, serve_script: str | None = None, serve_matcher: str = "*") -> dict[str, Any]:
    """The settings.json fragment for ``etch setup claude-code``: capture + auto-pipeline + statusline (+ serve)."""
    cap = {"hooks": [{"type": "command", "command": capture_script}]}
    end = {"hooks": [{"type": "command", "command": sessionend_script}]}
    hooks: dict[str, Any] = {
        "PostToolUse": [{"matcher": "*", **cap}],  # capture COMPLETED tool calls
        "SessionStart": [cap],
        "SessionEnd": [cap, end],
    }
    if serve_script is not None:  # PreToolUse exists only to serve a routine before a tool runs
        hooks["PreToolUse"] = [{"matcher": serve_matcher, "hooks": [{"type": "command", "command": serve_script}]}]
    return {"hooks": hooks, "statusLine": {"type": "command", "command": statusline_script_path, "padding": 1}}


def codex_setup_config(capture_script: str, stop_script: str, serve_script: str | None = None, serve_matcher: str = "*") -> dict[str, Any]:
    """The hooks.json / config.toml [hooks] fragment for ``etch setup codex`` (PascalCase events)."""
    cap = {"hooks": [{"type": "command", "command": capture_script}]}
    stop = {"hooks": [{"type": "command", "command": stop_script}]}
    config: dict[str, Any] = {
        "hooks": {
            "PostToolUse": [{"matcher": "*", **cap}],
            "SessionStart": [cap],
            "Stop": [cap, stop],
        }
    }
    if serve_script is not None:
        config["hooks"]["PreToolUse"] = [{"matcher": serve_matcher, "hooks": [{"type": "command", "command": serve_script}]}]
    return config


def opencode_setup_plugin(etch_cmd: str, db: str, serve_cmd: str | None = None, serve_tool: str | None = None) -> str:
    """Upgraded opencode plugin: capture + on session.idle auto-ingest and toast the savings line.

    With ``serve_cmd`` + ``serve_tool``, the plugin also wires live serving for that trigger tool in
    ``tool.execute.after``, the ONLY substitution path opencode offers (``before`` can mutate-args or
    throw, but cannot return a result). So enforcement overwrites ``output.output`` AFTER the tool ran
    (it replaces the result the model sees; it does not save the tool's own execution); advise toasts
    the hint. The auto-pipeline and serve consult run via ``sh -c "<cmd>"`` so a multi-word ``etch``
    invocation survives Bun's ``$`` argument escaping; ``showToast`` tries both known shapes.
    """
    ingest_cmd = f'{etch_cmd} ingest --harness opencode --db "{db}" --report-format none'
    report_cmd = f'{etch_cmd} report --db "{db}" --format statusline'
    serve_consts = ""
    serve_block = ""
    if serve_cmd and serve_tool:
        serve_consts = f"const SERVE_CMD = {serve_cmd!r}\nconst SERVE_TOOL = {serve_tool!r}\n"
        serve_block = (
            "      if (input?.tool === SERVE_TOOL) {\n"
            "        try {\n"
            "          const ev = JSON.stringify({ tool: input.tool, args: input?.args ?? {}, sessionID: input?.sessionID })\n"
            "          const out = (await $`echo ${ev} | sh -c ${SERVE_CMD}`.text()).trim()\n"
            '          const d = JSON.parse(out || "{}")\n'
            '          if (d.action === "serve") { output.output = d.message; output.title = "Etchplan routine" }\n'
            '          else if (d.action === "advise" && d.message) { await toast(d.message) }\n'
            "        } catch (_) {}\n"
            "      }\n"
        )
    return f'''// Etchplan plugin for opencode, capture + auto-report + savings toast{' + live serve' if serve_block else ''}.
// Copy into ~/.config/opencode/plugin/ AND ~/.config/opencode/plugins/ (the dir name varies by
// version, install to whichever your build scans), or a project .opencode/. Local-first.
import {{ appendFileSync, mkdirSync }} from "node:fs"
import {{ homedir }} from "node:os"
import {{ join }} from "node:path"

const dir = join(homedir(), ".etchplan")
const file = join(dir, "hook_events_opencode.jsonl")
const INGEST = {ingest_cmd!r}
const REPORT = {report_cmd!r}
{serve_consts}
export const EtchplanCapture = async ({{ $, client }}) => {{
  mkdirSync(dir, {{ recursive: true }})
  const write = (obj) => {{ try {{ appendFileSync(file, JSON.stringify(obj) + "\\n") }} catch (_) {{}} }}
  const toast = async (message) => {{
    // showToast shape varies across opencode versions; try nested then flat.
    try {{ await client.tui.showToast({{ body: {{ message, variant: "success" }} }}) }}
    catch (_) {{ try {{ await client.tui.showToast({{ message, variant: "success" }}) }} catch (_) {{}} }}
  }}
  return {{
    "tool.execute.after": async (input, output) => {{
      write({{
        session_id: input?.sessionID ?? "unknown_session",
        event: "tool.execute.after",
        tool: input?.tool,
        input: input?.args ?? output?.args ?? {{}},
        output: {{ title: output?.title, metadata: output?.metadata }},
        etchplan_ts: new Date().toISOString(),
      }})
{serve_block}    }},
    event: async ({{ event }}) => {{
      if (event?.type === "session.idle" || event?.type === "session.deleted") {{
        write({{ session_id: event?.properties?.sessionID ?? "unknown_session", event: event.type, etchplan_ts: new Date().toISOString() }})
        try {{
          await $`sh -c ${{INGEST}}`
          const line = (await $`sh -c ${{REPORT}}`.text()).trim()
          if (line) await toast(line)
        }} catch (_) {{}}
      }}
    }},
  }}
}}
'''


def mcp_server_command(etchplan_mcp_cmd: str, registry: str | None = None) -> dict[str, Any]:
    """Render an ``etchplan-mcp`` invocation as an MCP ``{command, args[, env]}`` server spec.

    ``etchplan_mcp_cmd`` is a whitespace-joined command (e.g. ``etchplan-mcp`` or
    ``uvx --from etchplan[mcp] etchplan-mcp``); the agent launches it over stdio. ``registry``,
    when given, binds compiled meta-tool bundles to your callables via ``ETCHPLAN_REGISTRY``.
    """
    parts = etchplan_mcp_cmd.split()
    spec: dict[str, Any] = {"command": parts[0], "args": parts[1:]}
    if registry:
        spec["env"] = {"ETCHPLAN_REGISTRY": registry}
    return spec


def mcp_json_config(etchplan_mcp_cmd: str, name: str = "etchplan", registry: str | None = None) -> dict[str, Any]:
    """The ``mcpServers`` JSON fragment shared by Claude Code, Claude Desktop, and Cursor."""
    return {"mcpServers": {name: mcp_server_command(etchplan_mcp_cmd, registry)}}


def mcp_toml_block(etchplan_mcp_cmd: str, name: str = "etchplan", registry: str | None = None) -> str:
    """The Codex ``config.toml`` ``[mcp_servers.<name>]`` block (Codex configures MCP in TOML).

    JSON string escaping is a valid TOML basic string for the command/args we emit, so we reuse it.
    """
    spec = mcp_server_command(etchplan_mcp_cmd, registry)
    args = ", ".join(json.dumps(arg) for arg in spec["args"])
    lines = [f"[mcp_servers.{name}]", f"command = {json.dumps(spec['command'])}", f"args = [{args}]"]
    if registry:
        lines += ["", f"[mcp_servers.{name}.env]", f"ETCHPLAN_REGISTRY = {json.dumps(registry)}"]
    return "\n".join(lines) + "\n"
