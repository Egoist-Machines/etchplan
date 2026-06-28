# SPDX-License-Identifier: Apache-2.0
"""Safety allowlist for compiled AppleScript/JXA, the desktop analog of ``code_safety``.

A compiled desktop routine is text handed to ``osascript``. Before execution it is statically
screened for the dangerous constructs: the shell escape hatch (``do shell script``), network/
exfiltration tools, and destructive verbs (delete / erase / empty trash / quit) which are allowed
only with explicit approval. Conservative by design, anything matching a forbidden pattern is
reported, and the caller falls back to the human/agent instead of executing.

This is a *preview* guard for the macOS computer-use segment (design-partner scope), not a v1
surface. Static screening of AppleScript is necessarily heuristic (there is no AST); the screen is
intentionally strict and pairs with the runtime fallback + audit + approval gates, not a substitute.
"""

from __future__ import annotations

import re

# name -> (pattern, requires_approval). Approval-gated verbs pass only when approve_mutations=True.
FORBIDDEN_PATTERNS: dict[str, tuple[re.Pattern[str], bool]] = {
    "shell_out": (re.compile(r"\bdo\s+shell\s+script\b", re.IGNORECASE), False),
    "nested_osascript": (re.compile(r"\bosascript\b", re.IGNORECASE), False),
    "network_tool": (re.compile(r"\b(curl|wget|nc|netcat| scp | ssh )\b", re.IGNORECASE), False),
    "destructive_delete": (re.compile(r"\b(delete|erase|empty\s+(the\s+)?trash)\b", re.IGNORECASE), True),
    "quit_app": (re.compile(r"\bquit\b", re.IGNORECASE), True),
    "shutdown": (re.compile(r"\b(shut\s+down|restart|log\s+out)\b", re.IGNORECASE), True),
}


def validate_applescript(source: str, approve_mutations: bool = False, max_chars: int = 20000) -> list[str]:
    """Return safety violations for an AppleScript routine; empty list = safe to execute.

    Unconditionally rejects shell-out, nested osascript, and network tools. Destructive/quit/
    shutdown verbs are rejected unless ``approve_mutations`` is set (the human-approval gate).
    """
    violations: list[str] = []
    if not source or not source.strip():
        return ["empty_script"]
    if len(source) > max_chars:
        violations.append(f"script_too_long: {len(source)} > {max_chars}")
    for name, (pattern, requires_approval) in FORBIDDEN_PATTERNS.items():
        if pattern.search(source):
            if requires_approval and approve_mutations:
                continue
            violations.append(name if not requires_approval else f"{name}_requires_approval")
    return violations
