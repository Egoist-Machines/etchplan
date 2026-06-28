# SPDX-License-Identifier: Apache-2.0
"""Per-task JIT compilation: generate a plan per task, validate, execute with fallback.

The paper's mechanism for HETEROGENEOUS tasks (where one mined cross-task plan
can't fit every task): a generator (an LLM) proposes a plan for the specific
task, which is validated against a tool catalog + declared invariants and only
executed if it passes, otherwise we fall back to the original agent. The
generated plan never runs unless it (a) uses only catalog tools, (b) parses as a
valid ExecutionPlan (which enforces idempotency/mutation-gate coverage), and
(c) satisfies declared pre/postcondition flow. Mined priors can seed the
generator (the trace-mining hybrid), but safety comes from reject-to-fallback,
not from trusting the LLM.

This module is the generic, deterministically-tested core. Real LLM plan
generation (OpenAIModelBackend.generate_plan) and a live benchmark run are the
gated next steps (see RELATED_WORK.md for how this per-task JIT path compares to prior work).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from etchplan_core.hashing import sha256_json
from etchplan_core.schemas.manifest import ToolInvariantManifest
from etchplan_core.schemas.plan import ExecutionPlan, iter_nodes_preorder
from etchplan_validator.static import validate_static


@dataclass
class ToolCatalogEntry:
    """One tool the generator may use: mutability, declared invariants, and (optionally)
    its real API contract (``doc``: param signature + response keys), so the generator
    works from actual contracts instead of guessing param names."""

    name: str
    mutability: str = "read_only"
    preconditions: list[str] = field(default_factory=list)
    postconditions: list[str] = field(default_factory=list)
    doc: str = ""


@dataclass
class ToolCatalog:
    """The closed set of tools a per-task generated plan is allowed to call."""

    entries: list[ToolCatalogEntry] = field(default_factory=list)

    def names(self) -> set[str]:
        """Base tool names (mode suffixes like ``[live]`` stripped) the plan may call."""
        return {entry.name.split("[")[0] for entry in self.entries}

    def manifests(self) -> dict[str, ToolInvariantManifest]:
        """Declared invariant manifests, keyed by (mode-qualified) tool name."""
        return {
            entry.name: ToolInvariantManifest(name=entry.name, preconditions=entry.preconditions, postconditions=entry.postconditions)
            for entry in self.entries
        }

    def describe(self) -> list[dict[str, Any]]:
        """JSON-safe catalog description for a generator prompt (includes API doc when present)."""
        rows = []
        for entry in self.entries:
            row: dict[str, Any] = {"name": entry.name, "mutability": entry.mutability}
            if entry.doc:
                row["doc"] = entry.doc
            if entry.preconditions or entry.postconditions:
                row["preconditions"] = entry.preconditions
                row["postconditions"] = entry.postconditions
            rows.append(row)
        return rows


# (instruction, catalog) -> ExecutionPlan | plan-dict | None (None = generator declines)
PlanGenerator = Callable[[str, ToolCatalog], Any]


def catalog_signature(catalog: ToolCatalog) -> str:
    """A stable signature of the catalog (names, mutability, declared invariants).

    Part of the cache key so a cached plan is only reused against the SAME catalog it was validated
    against, change a tool's mutability or invariants and the key changes, forcing re-generation.
    """
    return sha256_json(sorted(
        [entry.name, entry.mutability, sorted(entry.preconditions), sorted(entry.postconditions)]
        for entry in catalog.entries
    ))


def jit_cache_key(instruction: str, catalog: ToolCatalog) -> str:
    """Cache key for a (task, catalog) pair. The task text is whitespace-normalized but NOT
    lower-cased or otherwise lossily rewritten, distinct instructions get distinct plans.

    Per-run argument VALUES belong in the plan's ``inputs`` (which fill one cached plan), not in the
    instruction; so one cached plan serves many input values, while different task TEXT re-generates.
    """
    normalized = " ".join(instruction.split())
    return sha256_json({"task": normalized, "catalog": catalog_signature(catalog)}).split(":", 1)[1]


@dataclass
class JitCache:
    """A content-addressed store of VALIDATED per-task plans on disk (one JSON per key).

    The cache only ever holds plans that already passed validation, but callers re-validate on read
    (cheap, and keeps the safety story airtight): a plan executes only if it passes validation now,
    cached or not. The runtime still enforces every guard at execution time regardless.
    """

    directory: Path

    def load(self, key: str) -> ExecutionPlan | None:
        """Return the cached plan for ``key`` if present and parseable, else None (treated as a miss)."""
        from etchplan_compiler.serializer import read_plan

        path = self.directory / f"{key}.json"
        if not path.exists():
            return None
        try:
            return read_plan(path)
        except Exception:  # a corrupt/stale cache entry is a miss, not a crash
            return None

    def store(self, key: str, plan: ExecutionPlan) -> None:
        """Persist a validated plan under ``key``."""
        from etchplan_compiler.serializer import write_plan_json

        self.directory.mkdir(parents=True, exist_ok=True)
        write_plan_json(plan, self.directory / f"{key}.json")


def compile_per_task_cached(
    instruction: str,
    catalog: ToolCatalog,
    generator: PlanGenerator,
    cache: JitCache | None = None,
    extra_manifests: dict[str, ToolInvariantManifest] | None = None,
    use_cache: bool = True,
) -> dict[str, Any]:
    """compile_per_task with a validated-plan cache: a cache hit skips the generator entirely.

    On hit the cached plan is re-validated against the catalog before acceptance (so a since-changed
    catalog can still reject it). On miss the generator runs, and an accepted plan is cached. The
    result dict adds ``cached`` (bool) and ``cache_key`` to the compile_per_task fields.
    """
    key = jit_cache_key(instruction, catalog)
    if use_cache and cache is not None:
        hit = cache.load(key)
        if hit is not None:
            rejections: list[str] = []
            used = {node.tool for node in iter_nodes_preorder(hit.nodes) if node.type == "tool.call" and node.tool}
            out_of_catalog = sorted(used - catalog.names())
            if out_of_catalog:
                rejections.append(f"out_of_catalog_tools: {out_of_catalog}")
            rejections.extend(validate_static(hit, manifests={**catalog.manifests(), **(extra_manifests or {})}))
            accepted = not rejections
            return {"accepted": accepted, "plan": hit if accepted else None, "rejections": rejections, "cached": True, "cache_key": key}
    result = compile_per_task(instruction, catalog, generator, extra_manifests=extra_manifests)
    result["cached"] = False
    result["cache_key"] = key
    if use_cache and cache is not None and result["accepted"]:
        cache.store(key, result["plan"])
    return result


def compile_per_task(
    instruction: str,
    catalog: ToolCatalog,
    generator: PlanGenerator,
    extra_manifests: dict[str, ToolInvariantManifest] | None = None,
) -> dict[str, Any]:
    """Generate a plan for one task and validate it; reject (→ caller falls back) on any violation.

    Rejection reasons are explicit and auditable: ``generator_declined``,
    ``schema_invalid`` (failed ExecutionPlan validation, incl. mutation-safety),
    ``out_of_catalog_tools``, or any static/invariant-composition violation.
    """
    raw = generator(instruction, catalog)
    if raw is None:
        return {"accepted": False, "plan": None, "rejections": ["generator_declined"]}
    try:
        plan = raw if isinstance(raw, ExecutionPlan) else ExecutionPlan.model_validate(raw)
    except Exception as exc:  # malformed plan or mutation-safety violation in the schema validator
        return {"accepted": False, "plan": None, "rejections": [f"schema_invalid: {str(exc)[:200]}"]}
    rejections: list[str] = []
    # Pre-order walk so tools called inside control.foreach bodies are catalog-checked too.
    used_tools = {node.tool for node in iter_nodes_preorder(plan.nodes) if node.type == "tool.call" and node.tool}
    out_of_catalog = sorted(used_tools - catalog.names())
    if out_of_catalog:
        rejections.append(f"out_of_catalog_tools: {out_of_catalog}")
    manifests = {**catalog.manifests(), **(extra_manifests or {})}
    rejections.extend(validate_static(plan, manifests=manifests))
    accepted = not rejections
    return {"accepted": accepted, "plan": plan if accepted else None, "rejections": rejections}


def execute_per_task(
    instruction: str,
    inputs: dict[str, Any],
    catalog: ToolCatalog,
    generator: PlanGenerator,
    registry: Any,
    fallback_agent: Callable[..., dict[str, Any]] | None = None,
    extra_manifests: dict[str, ToolInvariantManifest] | None = None,
) -> dict[str, Any]:
    """Compile-per-task then execute the validated plan, or fall back when rejected."""
    return execute_per_task_cached(
        instruction, inputs, catalog, generator, registry,
        cache=None, fallback_agent=fallback_agent, extra_manifests=extra_manifests,
    )


def execute_per_task_cached(
    instruction: str,
    inputs: dict[str, Any],
    catalog: ToolCatalog,
    generator: PlanGenerator,
    registry: Any,
    cache: JitCache | None = None,
    fallback_agent: Callable[..., dict[str, Any]] | None = None,
    extra_manifests: dict[str, ToolInvariantManifest] | None = None,
    use_cache: bool = True,
) -> dict[str, Any]:
    """Compile-per-task (with optional validated-plan cache) then execute, or fall back when rejected.

    Adds ``jit`` metadata to the returned result (``cached``, ``cache_key``) so callers can see
    whether the generator was skipped. ``cache=None`` disables caching (same as ``execute_per_task``).
    """
    from etchplan_runtime.executor import PlanExecutor

    result = compile_per_task_cached(instruction, catalog, generator, cache=cache, extra_manifests=extra_manifests, use_cache=use_cache)
    jit_meta = {"cached": result.get("cached", False), "cache_key": result.get("cache_key")}
    if not result["accepted"]:
        marker: dict[str, Any] = {"status": "fallback", "reason": "per_task_jit_rejected", "rejections": result["rejections"], "inputs": inputs, "jit": jit_meta}
        if fallback_agent is not None:
            marker["agent_result"] = fallback_agent(inputs, reason="per_task_jit_rejected")
        return marker
    executed = PlanExecutor(result["plan"], registry=registry, fallback_agent=fallback_agent).run(inputs)
    executed["jit"] = jit_meta
    return executed
