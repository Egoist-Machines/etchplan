# SPDX-License-Identifier: Apache-2.0
"""Static ExecutionPlan validation rules for safety-critical constraints."""

from __future__ import annotations

from etchplan_core.schemas.manifest import ToolInvariantManifest
from etchplan_core.schemas.plan import LEGACY_MUTATING_TOOLS, ExecutionPlan, iter_nodes_preorder


def validate_static(plan: ExecutionPlan, manifests: dict[str, ToolInvariantManifest] | None = None) -> list[str]:
    """Return static validation violations without executing the plan.

    When invariant ``manifests`` are supplied, node order is additionally
    checked for state-flow correctness: each tool/function node's declared
    preconditions must be satisfied by facts established earlier (policy.check
    nodes establish their node id as a fact, so gates can be required).
    """
    errors: list[str] = []
    # Pre-order flattening so a mutating call inside a control.foreach body is checked
    # for gate ordering + idempotency exactly like a top-level one (body nodes appear
    # in execution order, after the foreach's own position).
    all_nodes = list(iter_nodes_preorder(plan.nodes))
    node_ids = {node.id for node in all_nodes}
    if "fallback_original_agent" not in plan.fallbacks:
        errors.append("missing fallback_original_agent")
    gate_seen = False
    for node in all_nodes:
        if node.id == "mutation_gate":
            gate_seen = True
        mutating = node.is_mutating_live() or (node.tool in LEGACY_MUTATING_TOOLS and node.type == "tool.call")
        if not mutating:
            continue
        if "idempotency_key" not in node.args:
            errors.append(f"{node.id} missing idempotency_key")
        if node.is_mutating_live():
            if "mutation_gate" not in node_ids:
                errors.append(f"{node.id} missing mutation_gate")
            elif not gate_seen:
                errors.append(f"{node.id} executes before mutation_gate")
    if plan.runtime_policies.write_mode != "guarded":
        errors.append("runtime write_mode must be guarded")
    if manifests:
        errors.extend(check_invariant_composition(plan, manifests))
    return errors


def check_invariant_composition(plan: ExecutionPlan, manifests: dict[str, ToolInvariantManifest]) -> list[str]:
    """Check declared pre/postcondition flow across the plan's node sequence."""
    errors: list[str] = []
    facts: set[str] = set()
    for node in iter_nodes_preorder(plan.nodes):
        if node.type == "policy.check":
            facts.add(node.id)
            continue
        name = node.tool if node.type == "tool.call" else node.function
        # Mode-qualified manifests ("billing.create_refund[live]") take
        # precedence so dry-run and live calls can declare different contracts.
        manifest = manifests.get(f"{name}[{node.mode}]") or manifests.get(name or "")
        if manifest is None:
            continue
        missing = [fact for fact in manifest.preconditions if fact not in facts]
        if missing:
            errors.append(f"{node.id} violates declared preconditions of {manifest.name}: missing {missing}")
        facts.update(manifest.postconditions)
    return errors
