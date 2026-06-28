"""Tests for the bounded control.foreach node: collection iteration + loop-aware safety.

foreach is the one control-flow construct the IR allows. These tests pin its two
load-bearing properties: (1) it runs its body once per collection item and collects
per-item outputs for a downstream reduce, and (2) mutation-safety (idempotency key +
gate) is enforced for mutating calls *inside* a loop body exactly as at the top level,
so the construct cannot become a hole in the write-gating story.
"""

from __future__ import annotations

import pytest
from etchplan_actions.refund_functions import build_refund_registry
from etchplan_actions.sandbox_refund import SandboxRefundTools, load_default_state
from etchplan_compiler.per_task_jit import ToolCatalog, ToolCatalogEntry, compile_per_task
from etchplan_core.schemas.plan import ExecutionPlan
from etchplan_runtime.executor import PlanExecutor
from etchplan_runtime.model_backend import _normalize_generated_node
from etchplan_validator.static import validate_static
from pydantic import ValidationError

BASE = {
    "apiVersion": "etchplan/v1alpha1",
    "kind": "ExecutionPlan",
    "metadata": {"plan_id": "p", "plan_version_id": "v", "name": "foreach", "description": "d", "source_patterns": [], "created_at": "1970-01-01T00:00:00Z"},
    "selector": {"workflow": "w"},
    "budget": {},
    "inputs": {"schema": {"type": "object"}},
    "fallbacks": {"fallback_original_agent": {"type": "agent.invoke", "agent": "original_agent"}},
}


def _plan(nodes: list[dict], outputs: dict | None = None) -> dict:
    """Assemble a minimal plan dict around the given nodes."""
    return {**BASE, "nodes": nodes, "outputs": outputs or {}}


def test_foreach_iterates_collection_and_collects_per_item_outputs() -> None:
    """A foreach over a listed collection runs its body per item and gathers each output var."""
    plan = ExecutionPlan.model_validate(_plan(
        nodes=[
            {"id": "list", "type": "tool.call", "tool": "orders.list_recent", "args": {"customer_id": "{{ inputs.customer_id }}"}, "output": {"var": "orders"}},
            {
                "id": "loop",
                "type": "control.foreach",
                "input": {"collection": "{{ vars.orders }}", "item_var": "order", "max_iterations": 10},
                "body": [{"id": "detail", "type": "tool.call", "tool": "orders.get_order", "args": {"order_id": "{{ vars.order.id }}"}, "output": {"var": "od"}}],
                "output": {"var": "gathered"},
            },
        ],
        outputs={"structured": {"gathered": "{{ vars.gathered }}"}},
    ))
    registry = build_refund_registry(SandboxRefundTools(load_default_state()))
    result = PlanExecutor(plan, registry=registry).run({"customer_id": "cust_eligible"})
    assert result["status"] == "success"
    gathered = result["structured"]["gathered"]
    # cust_eligible has exactly two orders in the fixture; each iteration fetched its detail.
    assert len(gathered) == 2
    amounts = sorted(entry["od"]["amount"] for entry in gathered)
    assert amounts == [13.5, 24.99]
    # Body tool calls counted into stats (1 list + 2 per-item get_order).
    assert result["stats"]["tool_calls"] == 3


def test_foreach_respects_max_iterations() -> None:
    """The loop stops at max_iterations even when the collection is longer."""
    plan = ExecutionPlan.model_validate(_plan(
        nodes=[
            {"id": "list", "type": "tool.call", "tool": "orders.list_recent", "args": {"customer_id": "{{ inputs.customer_id }}"}, "output": {"var": "orders"}},
            {
                "id": "loop",
                "type": "control.foreach",
                "input": {"collection": "{{ vars.orders }}", "item_var": "order", "max_iterations": 1},
                "body": [{"id": "detail", "type": "tool.call", "tool": "orders.get_order", "args": {"order_id": "{{ vars.order.id }}"}, "output": {"var": "od"}}],
                "output": {"var": "gathered"},
            },
        ],
        outputs={"structured": {"gathered": "{{ vars.gathered }}"}},
    ))
    registry = build_refund_registry(SandboxRefundTools(load_default_state()))
    result = PlanExecutor(plan, registry=registry).run({"customer_id": "cust_eligible"})
    assert len(result["structured"]["gathered"]) == 1


def test_mutating_node_inside_foreach_body_requires_idempotency_key() -> None:
    """A live mutating call hidden in a loop body is rejected at validation without a key."""
    with pytest.raises(ValidationError, match="idempotency_key"):
        ExecutionPlan.model_validate(_plan(nodes=[
            {"id": "mutation_gate", "type": "policy.check", "input": {"predicates": ["inputs.ok == true"]}},
            {
                "id": "loop",
                "type": "control.foreach",
                "input": {"collection": "{{ vars.orders }}", "item_var": "order"},
                "body": [{"id": "write", "type": "tool.call", "tool": "billing.create_refund", "mutability": "reversible_write", "args": {"order_id": "{{ vars.order.id }}"}}],
            },
        ]))


def test_mutating_foreach_body_with_gate_and_key_validates_statically() -> None:
    """With a preceding gate and per-item idempotency key, a mutating loop body is accepted."""
    plan = ExecutionPlan.model_validate(_plan(nodes=[
        {"id": "mutation_gate", "type": "policy.check", "input": {"predicates": ["inputs.ok == true"]}},
        {
            "id": "loop",
            "type": "control.foreach",
            "input": {"collection": "{{ vars.orders }}", "item_var": "order"},
            "body": [{
                "id": "write", "type": "tool.call", "tool": "billing.create_refund", "mutability": "reversible_write",
                "args": {"order_id": "{{ vars.order.id }}", "idempotency_key": "{{ vars.order.id }}"},
            }],
        },
    ]))
    assert validate_static(plan) == []


def _foreach_plan_dict(body_tool: str) -> dict:
    """A generated-shape plan dict that lists then loops, calling ``body_tool`` per item."""
    return _plan(
        nodes=[
            {"id": "list", "type": "tool.call", "tool": "orders.list_recent", "args": {"customer_id": "{{ inputs.customer_id }}"}, "output": {"var": "orders"}},
            {
                "id": "loop", "type": "control.foreach",
                "input": {"collection": "{{ vars.orders }}", "item_var": "order"},
                "body": [{"id": "detail", "type": "tool.call", "tool": body_tool, "args": {"order_id": "{{ vars.order.id }}"}, "output": {"var": "od"}}],
                "output": {"var": "gathered"},
            },
        ],
        outputs={"structured": {"gathered": "{{ vars.gathered }}"}},
    )


def test_compile_per_task_catalog_check_recurses_into_foreach_body() -> None:
    """An off-catalog tool used only inside a foreach body is still rejected (no hiding in loops)."""
    catalog = ToolCatalog(entries=[ToolCatalogEntry(name="orders.list_recent"), ToolCatalogEntry(name="orders.get_order")])
    ok = compile_per_task("x", catalog, lambda *_: _foreach_plan_dict("orders.get_order"))
    assert ok["accepted"], ok["rejections"]
    bad = compile_per_task("x", catalog, lambda *_: _foreach_plan_dict("evil.exfiltrate"))
    assert not bad["accepted"]
    assert any("out_of_catalog_tools" in r and "evil.exfiltrate" in r for r in bad["rejections"])


def test_normalize_generated_node_coerces_guards_inside_foreach_body() -> None:
    """Guard-string normalization recurses into foreach bodies so body guards validate."""
    node = _normalize_generated_node({
        "id": "loop", "type": "control.foreach", "input": {"collection": "{{ vars.xs }}"},
        "body": [{"id": "inner", "type": "tool.call", "tool": "t", "guards": ["vars.inner.ok == true"]}],
    })
    body_guard = node["body"][0]["guards"][0]
    assert body_guard == {"assert": "vars.inner.ok == true", "on_fail": "fallback_original_agent"}
