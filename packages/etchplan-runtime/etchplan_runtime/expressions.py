# SPDX-License-Identifier: Apache-2.0
"""Small guard-expression evaluator for compiled plan guards and gate predicates.

Supported grammar (one comparison per expression, no boolean connectives):

    <dotted.path> <op> <literal>

where ``op`` is one of ``== != >= <= > < in not_in`` and ``literal`` is JSON
(null, true, false, number, double-quoted string, or array for the ``in`` ops)
with single-quoted strings accepted for convenience. Paths resolve against the
executor context via etchplan_runtime.templating. A missing path or a type mismatch
makes the guard fail (returns False); guards can only pass or fail, never
repair state.
"""

from __future__ import annotations

import json
import re
from typing import Any

from etchplan_runtime.templating import lookup_path

EXPRESSION_RE = re.compile(
    r"^\s*(?P<path>[A-Za-z_][\w.]*)\s*(?P<op>==|!=|>=|<=|>|<|not_in|in)\s*(?P<literal>.+?)\s*$"
)


class GuardExpressionError(ValueError):
    """Raised when a guard expression cannot be parsed."""


def parse_literal(text: str) -> Any:
    """Parse a guard literal as JSON, accepting null and single-quoted strings."""
    normalized = text.strip()
    if normalized == "null":
        return None
    if len(normalized) >= 2 and normalized[0] == "'" and normalized[-1] == "'":
        normalized = '"' + normalized[1:-1] + '"'
    if normalized.startswith("[") and "'" in normalized:
        normalized = normalized.replace("'", '"')
    try:
        return json.loads(normalized)
    except json.JSONDecodeError as exc:
        raise GuardExpressionError(f"unparseable guard literal: {text!r}") from exc


def evaluate_guard(expression: str, context: dict[str, Any]) -> bool:
    """Evaluate one guard expression against the execution context."""
    match = EXPRESSION_RE.match(expression)
    if match is None:
        raise GuardExpressionError(f"unparseable guard expression: {expression!r}")
    actual = lookup_path(match.group("path"), context)
    operator = match.group("op")
    expected = parse_literal(match.group("literal"))
    if operator == "==":
        return actual == expected
    if operator == "!=":
        return actual != expected
    if operator == "in":
        return isinstance(expected, list) and actual in expected
    if operator == "not_in":
        return isinstance(expected, list) and actual not in expected
    if not isinstance(actual, (int, float)) or isinstance(actual, bool):
        return False
    if not isinstance(expected, (int, float)) or isinstance(expected, bool):
        return False
    if operator == ">=":
        return actual >= expected
    if operator == "<=":
        return actual <= expected
    if operator == ">":
        return actual > expected
    return actual < expected
