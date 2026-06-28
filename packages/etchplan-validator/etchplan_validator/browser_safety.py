# SPDX-License-Identifier: Apache-2.0
"""Safety screen for compiled browser routines, the web analog of ``osascript_safety``.

A browser routine is a list of semantic actions re-issued through a driver. Before replay it is screened
for the dangerous shapes: navigations to non-web schemes (the script/file escape hatches), entering
credentials into a field, and destructive or financial controls (buy / pay / delete / transfer) which
are allowed only with explicit approval. Conservative by design: anything matching a forbidden shape is
reported and the caller falls back instead of replaying.

This is a *preview* guard for the agent web computer-use segment, paired with the runtime fallback,
audit, and approval gates, not a substitute for them.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlparse

# Only web navigations replay; everything else (javascript:, data:, file:, chrome:, about:, blob:) is the
# escape hatch and is refused outright. Relative/empty URLs (same-page) are allowed.
ALLOWED_SCHEMES = {"http", "https", ""}

# Element/field names that must never be auto-filled: entering credentials/financial identifiers is
# prohibited and is refused unconditionally (not approval-gated).
CREDENTIAL_RE = re.compile(r"\b(password|passwd|credit\s*card|card\s*number|cardnumber|cvv|cvc|ssn|social\s*security|routing\s*number)\b", re.IGNORECASE)

# Destructive or financial controls: allowed only with explicit approval (the mutation gate).
DESTRUCTIVE_RE = re.compile(r"\b(buy|purchase|checkout|pay|payment|place\s*order|confirm\s*order|delete|remove\s*account|transfer|send\s*money|withdraw)\b", re.IGNORECASE)


def _as_op_args(action: Any) -> tuple[str, dict[str, Any]]:
    """Accept either a BrowserAction or a serialized ``{op, args}`` dict."""
    if isinstance(action, dict):
        return str(action.get("op", "")), dict(action.get("args", {}))
    return str(getattr(action, "op", "")), dict(getattr(action, "args", {}))


def validate_browser_routine(actions: list[Any], approve_mutations: bool = False, max_actions: int = 200) -> list[str]:
    """Return safety violations for a browser routine; empty list = safe to replay.

    Unconditionally rejects non-web navigation schemes and credential entry. Destructive/financial
    controls are rejected unless ``approve_mutations`` is set (the human-approval gate).
    """
    violations: list[str] = []
    if not actions:
        return ["empty_routine"]
    if len(actions) > max_actions:
        violations.append(f"routine_too_long: {len(actions)} > {max_actions}")
    for action in actions:
        op, args = _as_op_args(action)
        if op == "navigate":
            scheme = urlparse(str(args.get("url", ""))).scheme.lower()
            if scheme not in ALLOWED_SCHEMES:
                violations.append(f"unsafe_scheme:{scheme}")
        target = f"{args.get('name', '')} {args.get('field', '')}"
        if CREDENTIAL_RE.search(target):
            violations.append("credential_entry")
        elif DESTRUCTIVE_RE.search(target) and not approve_mutations:
            violations.append("destructive_control_requires_approval")
    return violations
