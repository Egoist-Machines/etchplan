# SPDX-License-Identifier: Apache-2.0
"""MCP proxy: front an upstream MCP server and transparently serve approved single-call substitutions.

An MCP proxy is the ONE place transparent substitution is actually possible. In-harness pre-tool hooks
(Claude Code, Codex, opencode) cannot return a synthetic tool result, the best they can do is block the
call and tell the model the answer. A proxy, by contrast, *is* the server from the agent's perspective, so
it can return a result for a forwarded tool call without the upstream ever running it.

The honest boundary: a proxy serves SINGLE tool calls. It cannot transparently substitute a multi-step
*bundle* (a meta-tool), because the agent emits calls one at a time and reacts to each result, the proxy
never sees "the bundle", only the next call. So:

  * Single deterministic/idempotent calls with a known result for known inputs  -> served transparently here.
  * Multi-step bundles (meta-tools) and routines                                -> exposed as ADDED named
    tools the agent chooses to call (see ``server.py``), not silently substituted.

Safety mirrors the rest of Etchplan: a substitution serves only when it is ``approved`` (approve-to-serve),
and a substitution for a MUTATING tool is never served silently, it requires ``enforce=True`` (the explicit
opt-in), because replacing a real side effect with a canned response is not something to do by default. The
core (``Substitution`` / ``SubstitutionPolicy`` / ``McpProxy``) has no ``mcp`` dependency and is unit-tested
directly; ``server.py`` wires it to a live upstream.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from etchplan_core.hashing import sha256_json


def input_signature(args: dict[str, Any] | None) -> str:
    """Stable signature of a call's arguments, the match key for a substitution (exact-match)."""
    return sha256_json(args or {})


@dataclass
class Substitution:
    """A deterministic response to serve for one ``tool`` call whose arguments match ``signature``.

    ``cost_usd``/``latency_ms`` are the upstream cost/latency this serve AVOIDS (recorded as the saving).
    A substitution serves only when ``approval_status == "approved"`` (or the proxy runs with
    ``enforce=True``); a ``mutating`` substitution additionally never serves unless ``enforce=True``.
    """

    tool: str
    signature: str
    response: Any
    approval_status: str = "draft"
    mutating: bool = False
    cost_usd: float = 0.0
    latency_ms: float = 0.0

    def servable(self, enforce: bool) -> bool:
        """Whether this substitution may serve now (approve-to-serve + mutation gate)."""
        if self.mutating and not enforce:
            return False  # never silently replace a real side effect
        return enforce or self.approval_status == "approved"


@dataclass
class SubstitutionPolicy:
    """The set of approved single-call substitutions, keyed by (tool, argument-signature)."""

    substitutions: dict[tuple[str, str], Substitution] = field(default_factory=dict)

    def add(self, substitution: Substitution) -> None:
        """Register a substitution (last write wins for a given (tool, signature))."""
        self.substitutions[(substitution.tool, substitution.signature)] = substitution

    def lookup(self, tool: str, args: dict[str, Any] | None, enforce: bool = False) -> Substitution | None:
        """Return the servable substitution for this exact call, or None (→ forward upstream)."""
        found = self.substitutions.get((tool, input_signature(args)))
        if found is None or not found.servable(enforce):
            return None
        return found

    @classmethod
    def from_dir(cls, directory: str | Path) -> SubstitutionPolicy:
        """Load substitutions from a directory of ``*.json`` files (one substitution each).

        A file may carry an explicit ``signature``, or ``match_inputs`` (the arg dict) from which the
        signature is computed, so substitutions can be authored against concrete example inputs.
        """
        base = Path(directory)
        policy = cls()
        if not base.exists():
            return policy
        for path in sorted(base.glob("*.json")):
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                signature = raw.get("signature") or input_signature(raw.get("match_inputs"))
                policy.add(Substitution(
                    tool=raw["tool"],
                    signature=signature,
                    response=raw["response"],
                    approval_status=raw.get("approval_status", "draft"),
                    mutating=bool(raw.get("mutating", False)),
                    cost_usd=float(raw.get("cost_usd", 0.0)),
                    latency_ms=float(raw.get("latency_ms", 0.0)),
                ))
            except (KeyError, ValueError, TypeError):
                continue  # a malformed substitution file is skipped, not fatal
        return policy


@dataclass
class McpProxy:
    """Front an upstream MCP server: serve an approved substitution on match, else forward upstream.

    ``upstream`` is ``call(tool, args) -> result`` (supplied by the live MCP client in ``server.py``, or a
    fake in tests). ``enforce`` is the explicit opt-in to serve unapproved/mutating substitutions. ``on_serve``
    is an optional hook called with each served record (e.g. to append a savings-ledger row).
    """

    upstream: Callable[[str, dict[str, Any]], Any]
    policy: SubstitutionPolicy
    enforce: bool = False
    on_serve: Callable[[dict[str, Any]], None] | None = None

    def handle_tool_call(self, tool: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
        """Resolve one tool call: ``served_by="etchplan"`` (substituted) or ``"upstream"`` (forwarded)."""
        args = args or {}
        substitution = self.policy.lookup(tool, args, enforce=self.enforce)
        if substitution is not None:
            record = {
                "tool": tool,
                "served_by": "etchplan",
                "result": substitution.response,
                "saved_usd": substitution.cost_usd,
                "saved_ms": substitution.latency_ms,
                "approval_status": substitution.approval_status,
            }
            if self.on_serve is not None:
                self.on_serve(record)
            return record
        return {"tool": tool, "served_by": "upstream", "result": self.upstream(tool, args)}
