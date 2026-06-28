# SPDX-License-Identifier: Apache-2.0
"""Etchplan operations as plain functions, the implementation behind the MCP tools.

These reuse the same library calls the CLI uses (Repository, mine_patterns, compile_pattern),
return JSON-able summaries, and have no MCP dependency, so they are unit-testable directly.
``server.py`` registers them as MCP tools when the optional ``mcp`` extra is installed.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from etchplan_compiler.planner import PlanSynthesisError, compile_pattern
from etchplan_miner.sequence_mining import mine_patterns
from etchplan_store.repository import Repository


def status(db: str = ".etchplan.sqlite") -> dict[str, Any]:
    """Return counts of stored traces, patterns, and plans for an Etchplan database."""
    repo = Repository(Path(db))
    try:
        return {"db": db, "traces": len(repo.list_traces()), "patterns": len(repo.list_patterns()), "plans": len(repo.list_plan_stats())}
    finally:
        repo.close()


def mine(db: str = ".etchplan.sqlite", min_support: int = 5, persist: bool = True) -> dict[str, Any]:
    """Mine repeated workflows from stored traces (optionally persisting them); return a compact summary."""
    repo = Repository(Path(db))
    try:
        patterns = mine_patterns(repo.list_traces(), min_support=min_support)
        if persist:
            for pattern in patterns:
                repo.upsert_pattern(pattern)
        return {
            "db": db,
            "min_support": min_support,
            "count": len(patterns),
            "patterns": [{"pattern_id": p.pattern_id, "support": p.support, "steps": [s.name for s in p.steps]} for p in patterns[:20]],
        }
    finally:
        repo.close()


def compile_workflow(db: str, pattern_id: str) -> dict[str, Any]:
    """Compile a mined pattern into a guarded plan; return a summary (mutating patterns are refused)."""
    repo = Repository(Path(db))
    try:
        pattern = repo.get_pattern(pattern_id)
    finally:
        repo.close()
    try:
        plan = compile_pattern(pattern)
    except PlanSynthesisError as exc:
        return {"pattern_id": pattern_id, "compiled": False, "reason": str(exc)}
    return {
        "pattern_id": pattern_id,
        "compiled": True,
        "plan_id": plan.metadata.plan_id,
        "nodes": len(plan.nodes),
        "node_types": sorted({node.type for node in plan.nodes}),
        "has_mutation_gate": any(node.id == "mutation_gate" for node in plan.nodes),
        "mutating_live": any(node.is_mutating_live() for node in plan.nodes),
    }


def plan_stats(db: str = ".etchplan.sqlite") -> list[dict[str, Any]]:
    """Return per-plan ROI/lifecycle stats (invocations, fallback rate, drift status)."""
    repo = Repository(Path(db))
    try:
        return repo.list_plan_stats()
    finally:
        repo.close()


def _resolve_attr(spec: str) -> Any:
    """Resolve a ``module:attribute`` spec (bring-your-own tools), importing from the current dir."""
    import importlib
    import os
    import sys

    module_name, _, attr = spec.partition(":")
    if not attr:
        raise ValueError(f"expected 'module:attribute', got {spec!r}")
    if os.getcwd() not in sys.path:
        sys.path.insert(0, os.getcwd())
    return getattr(importlib.import_module(module_name), attr)


def run_meta_tool(plan_path: str, inputs: dict[str, Any] | None = None, registry: str | None = None) -> dict[str, Any]:
    """Run a compiled Etchplan meta-tool plan with caller-supplied inputs; return its structured result.

    A meta-tool is a bundled, data-flow-connected sub-sequence compiled by ``etch compile meta-tool``;
    exposing it here lets an agent invoke the whole bundle as one deterministic MCP call (zero model
    calls). ``registry`` is a ``module:attr`` spec binding the plan's tool names to your callables
    (a Registry or a zero-arg factory); omit it to run the bundled refund-demo tools.
    """
    from etchplan_compiler.serializer import read_plan
    from etchplan_runtime.executor import PlanExecutor

    plan = read_plan(Path(plan_path))
    if registry:
        bound = _resolve_attr(registry)
        executor = PlanExecutor(plan, registry=bound() if callable(bound) else bound)
    else:
        from etchplan_actions.sandbox_refund import SandboxRefundTools, load_default_state

        executor = PlanExecutor(plan, SandboxRefundTools(load_default_state()))
    result = executor.run(inputs or {})
    return {"plan_id": plan.metadata.plan_id, "status": result.get("status"), "structured": result.get("structured")}


def _meta_tool_descriptor(plan_path: Path) -> dict[str, Any]:
    """Build an MCP-tool descriptor (name, params, bundled steps) for a compiled meta-tool plan."""
    import re

    from etchplan_compiler.serializer import read_plan

    plan = read_plan(plan_path)
    bundles = [node.tool or node.function for node in plan.nodes if (node.tool or node.function)]
    params = sorted(plan.inputs.get("schema", {}).get("required", []))
    tool_name = re.sub(r"[^0-9a-z]+", "_", (plan.metadata.name or plan.metadata.plan_id).lower()).strip("_")
    return {
        "path": str(plan_path),
        "plan_id": plan.metadata.plan_id,
        "tool_name": tool_name,
        "bundles": bundles,
        "params": params,
        "approval_status": plan.metadata.approval_status,
        "description": f"Run the deterministic meta-tool bundling {' → '.join(bundles)} as one call. Inputs: {', '.join(params) or 'none'}. (approval_status={plan.metadata.approval_status})",
    }


def discover_meta_tools(registry_dir: str | None = None) -> list[dict[str, Any]]:
    """Load compiled meta-tool descriptors from the registry dir (default ``~/.etchplan/meta_tools``)."""
    from etchplan_core.paths import meta_tools_dir

    base = Path(registry_dir) if registry_dir else meta_tools_dir()
    if not base.exists():
        return []
    descriptors = []
    for plan_path in sorted(base.glob("*.json")) + sorted(base.glob("*.yaml")):
        try:
            descriptors.append(_meta_tool_descriptor(plan_path))
        except Exception:  # a malformed plan file should not break discovery
            continue
    return descriptors


def list_meta_tools(registry_dir: str | None = None) -> list[dict[str, Any]]:
    """List the compiled meta-tools available to the agent (id, bundled steps, params, approval)."""
    return [{key: descriptor[key] for key in ("plan_id", "tool_name", "bundles", "params", "approval_status")} for descriptor in discover_meta_tools(registry_dir)]
