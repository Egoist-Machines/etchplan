# SPDX-License-Identifier: Apache-2.0
"""Variable-path resolution and `{{ ... }}` template substitution for plan execution."""

from __future__ import annotations

import re
from typing import Any

TOKEN_RE = re.compile(r"\{\{\s*([A-Za-z_][\w.]*)\s*\}\}")


class TemplateResolutionError(KeyError):
    """Raised when a template references a path that does not exist in the context."""


def resolve_path(path: str, context: dict[str, Any]) -> Any:
    """Resolve a dotted path against inputs/vars/runtime namespaces.

    Bare roots (no ``inputs.``/``vars.``/``runtime.`` prefix) are looked up in
    ``vars`` first and then ``inputs``. Missing intermediate keys raise
    TemplateResolutionError so plan bugs surface as audited fallbacks instead of
    silently propagating None.
    """
    parts = path.split(".")
    if parts[0] in {"inputs", "vars", "runtime"}:
        current: Any = context.get(parts[0], {})
        parts = parts[1:]
    else:
        scope = context.get("vars", {})
        if parts[0] not in scope:
            scope = context.get("inputs", {})
        if parts[0] not in scope:
            raise TemplateResolutionError(f"unknown variable root: {path}")
        current = scope
    for part in parts:
        if isinstance(current, dict):
            if part not in current:
                raise TemplateResolutionError(f"missing key {part!r} while resolving {path!r}")
            current = current[part]
        else:
            raise TemplateResolutionError(f"cannot descend into non-object at {part!r} in {path!r}")
    return current


def lookup_path(path: str, context: dict[str, Any]) -> Any:
    """Resolve a dotted path, returning None for missing values instead of raising."""
    try:
        return resolve_path(path, context)
    except TemplateResolutionError:
        return None


def resolve_value(value: Any, context: dict[str, Any]) -> Any:
    """Recursively resolve templates inside strings, dicts, and lists."""
    if isinstance(value, dict):
        return {key: resolve_value(nested, context) for key, nested in value.items()}
    if isinstance(value, list):
        return [resolve_value(item, context) for item in value]
    if isinstance(value, str):
        return resolve_string(value, context)
    return value


def resolve_string(text: str, context: dict[str, Any]) -> Any:
    """Resolve one string template, preserving object types for single-token templates."""
    exact = TOKEN_RE.fullmatch(text.strip())
    if exact:
        return resolve_path(exact.group(1), context)
    return TOKEN_RE.sub(lambda match: _as_text(resolve_path(match.group(1), context)), text)


def _as_text(value: Any) -> str:
    """Render an interpolated template value as plain text."""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)
