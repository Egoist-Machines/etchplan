# SPDX-License-Identifier: Apache-2.0
"""Runtime registries binding plan node names to concrete tool and function backends."""

from __future__ import annotations

import inspect
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any


class PolicyViolation(Exception):
    """Raised by policy checks when a mutation must be blocked."""


class UnknownBindingError(KeyError):
    """Raised when a plan references a tool, function, template, or policy not registered."""


@dataclass
class Registry:
    """Name-to-callable bindings used by the generic plan executor.

    Tools and functions are called with the node's resolved args as keyword
    arguments. Policies receive the resolved node input and raise
    PolicyViolation to block execution. ``model_backend``, when set, services
    partial-LLM nodes (model.extract / model.classifier / model.generate);
    otherwise those nodes fall back to the ``functions`` registry.
    """

    tools: dict[str, Callable[..., Any]] = field(default_factory=dict)
    functions: dict[str, Callable[..., Any]] = field(default_factory=dict)
    templates: dict[str, Callable[..., Any]] = field(default_factory=dict)
    policies: dict[str, Callable[[dict[str, Any]], None]] = field(default_factory=dict)
    model_backend: Any | None = None

    def call_tool(self, name: str | None, args: dict[str, Any], mode: str | None = None) -> Any:
        """Invoke a registered tool, passing dry_run=True when the node runs in dry-run mode."""
        handler = self._lookup(self.tools, name, "tool")
        if mode == "dry_run" and "dry_run" in inspect.signature(handler).parameters:
            return handler(**args, dry_run=True)
        return handler(**args)

    def call_function(self, name: str | None, args: dict[str, Any]) -> Any:
        """Invoke a registered deterministic function or model stand-in."""
        return self._lookup(self.functions, name, "function")(**args)

    def render_template(self, name: str | None, args: dict[str, Any]) -> Any:
        """Render a registered response template."""
        return self._lookup(self.templates, name, "template")(**args)

    def check_policy(self, name: str | None, payload: dict[str, Any]) -> None:
        """Run a registered policy check; PolicyViolation aborts the node."""
        self._lookup(self.policies, name, "policy")(payload)

    @staticmethod
    def _lookup(table: dict[str, Callable[..., Any]], name: str | None, kind: str) -> Callable[..., Any]:
        """Return the callable bound to a name or raise UnknownBindingError."""
        if name is None or name not in table:
            raise UnknownBindingError(f"no {kind} registered for {name!r}")
        return table[name]
