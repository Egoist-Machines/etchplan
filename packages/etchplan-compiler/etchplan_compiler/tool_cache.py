# SPDX-License-Identifier: Apache-2.0
"""Synthesized cached tools, the paper's planner cache (action -> compiled code).

A CachedTool is a validated sub-plan (a reusable workflow fragment, e.g. "authenticate
to app X and return an access_token") compiled ONCE and reused across tasks, instead of
the LLM re-deriving it per task. This is the JIT-compiler half of arXiv:2605.21470: hot
sub-workflows are compiled, cached, and called like ordinary tools. Reuse buys two things
we measured the lack of: lower generation cost (per-task plans are shorter) and reliability
(the cached fragment is validated once, not re-guessed each task, the auth fragment is the
canonical example, since per-task auth guessing is exactly what broke the AppWorld run).

A cached tool executes as a composite registry tool: calling it runs its sub-plan through a
nested PlanExecutor over the same registry and returns the sub-plan's structured output.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from etchplan_core.ids import stable_id
from etchplan_core.schemas.plan import ExecutionPlan, PlanBudget, PlanMetadata, PlanNode, PlanSelector
from etchplan_core.schemas.policy import RuntimePolicy


@dataclass
class CachedTool:
    """One compiled, reusable sub-workflow callable like a tool.

    ``nodes`` are PlanNode dicts (may reference ``{{ inputs.* }}`` params and internal
    ``{{ vars.* }}``); ``outputs`` defines the structured value the caller receives.
    """

    name: str
    nodes: list[dict[str, Any]]
    inputs: list[str] = field(default_factory=list)
    outputs: dict[str, Any] = field(default_factory=dict)
    provenance: dict[str, Any] = field(default_factory=dict)


@dataclass
class ToolCache:
    """A persistable cache of compiled sub-workflows, keyed by tool name."""

    tools: dict[str, CachedTool] = field(default_factory=dict)

    def add(self, tool: CachedTool) -> None:
        """Insert or replace a cached tool."""
        self.tools[tool.name] = tool

    def get(self, name: str) -> CachedTool | None:
        """Return a cached tool by name, or None."""
        return self.tools.get(name)

    def names(self) -> set[str]:
        """Return the set of cached tool names."""
        return set(self.tools)

    def to_json(self) -> dict[str, Any]:
        """Serialize the cache to a JSON-safe dict."""
        return {
            name: {"name": t.name, "nodes": t.nodes, "inputs": t.inputs, "outputs": t.outputs, "provenance": t.provenance}
            for name, t in self.tools.items()
        }

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> ToolCache:
        """Rebuild a cache from its JSON form."""
        cache = cls()
        for value in data.values():
            cache.add(CachedTool(name=value["name"], nodes=value["nodes"], inputs=value.get("inputs", []), outputs=value.get("outputs", {}), provenance=value.get("provenance", {})))
        return cache


def cached_tool_plan(tool: CachedTool) -> ExecutionPlan:
    """Wrap a cached tool's sub-plan as a runnable ExecutionPlan."""
    return ExecutionPlan(
        apiVersion="etchplan/v1alpha1",
        kind="ExecutionPlan",
        metadata=PlanMetadata(
            plan_id="cachedtool_" + tool.name.replace(".", "_"),
            plan_version_id=stable_id("cachedtool", {"name": tool.name, "nodes": tool.nodes}),
            name=tool.name,
            description=f"cached compiled sub-workflow: {tool.name}",
            source_patterns=[],
            created_at=datetime.now(UTC).isoformat(),
        ),
        selector=PlanSelector(workflow="cached_tool"),
        budget=PlanBudget(),
        inputs={"schema": {"type": "object", "properties": {p: {} for p in tool.inputs}}},
        nodes=[PlanNode(**node) for node in tool.nodes],
        outputs=tool.outputs or {"structured": {}},
        fallbacks={"fallback_original_agent": {"type": "agent.invoke", "agent": "original_agent"}},
        runtime_policies=RuntimePolicy(),
    )


def register_cached_tools(registry: Any, cache: ToolCache) -> None:
    """Bind each cached tool into ``registry.tools`` as a composite callable.

    Calling a cached tool runs its validated sub-plan through a nested PlanExecutor over
    the same registry and returns the sub-plan's structured output; a sub-plan that does
    not complete raises, so the caller's guard/fallback handles it like any tool failure.
    """
    from etchplan_runtime.executor import PlanExecutor

    for name, tool in cache.tools.items():
        plan = cached_tool_plan(tool)

        def _make(bound_plan: ExecutionPlan) -> Any:
            def _call(**kwargs: Any) -> Any:
                outcome = PlanExecutor(bound_plan, registry=registry).run(kwargs)
                if outcome.get("status") != "success":
                    raise RuntimeError(f"cached tool {bound_plan.metadata.name} did not complete: {outcome.get('reason')}")
                return outcome.get("structured") if outcome.get("structured") else outcome.get("response")

            return _call

        registry.tools[name] = _make(plan)
