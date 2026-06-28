# SPDX-License-Identifier: Apache-2.0
"""Shared builder that wraps a computer-use routine (desktop or browser) as a trust-loop ExecutionPlan.

Both substrates compile to the same plan shape, one ``<substrate>.execute`` tool node behind a
``mutation_gate`` policy, so live replay rides the SAME trust machinery as plan execution (shadow,
approve, canary, drift kill-switch, audit, mutation gate) rather than a parallel path. The only
differences are the tool/policy names and the safety screen behind them, passed in by the substrate
wrappers (``desktop_plan``, ``browser_plan``).
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from etchplan_core.ids import stable_id
from etchplan_core.schemas.plan import ExecutionPlan, PlanBudget, PlanMetadata, PlanNode, PlanSelector
from etchplan_core.schemas.policy import RuntimePolicy

# Field values that are part of a routine's structure (separators), not per-call arguments.
_CONSTANT_VALUES = {"\n", "\t", " ", ""}


def parameterize_args(serialized: list[dict[str, Any]], variable_keys: tuple[str, ...]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Lift meaningful values under ``variable_keys`` to ``{{ inputs.pN }}`` plan inputs.

    The routine becomes a template: a captured/mined value (including a redacted placeholder like
    ``[REDACTED_EMAIL]``) is replaced with an input reference so replay binds a fresh per-call argument
    instead of baking the captured one. Structural separators stay constant.
    """
    templated: list[dict[str, Any]] = []
    schema_props: dict[str, Any] = {}
    counter = 0
    for action in serialized:
        args = dict(action["args"])
        for key in variable_keys:
            value = args.get(key)
            if isinstance(value, str) and value not in _CONSTANT_VALUES and "{{" not in value:
                param = f"p{counter}"
                counter += 1
                args[key] = f"{{{{ inputs.{param} }}}}"
                schema_props[param] = {"type": "string", "description": f"{action['op']} {key} (e.g. {value[:60]!r})"}
        templated.append({**action, "args": args})
    return templated, schema_props


def compile_routine_to_plan(
    serialized: list[dict[str, Any]],
    *,
    substrate: str,
    name: str,
    tool: str,
    policy: str,
    description: str,
    workflow: str | None = None,
    parameterize: bool = False,
    variable_keys: tuple[str, ...] = (),
) -> ExecutionPlan:
    """Wrap a serialized routine as an ExecutionPlan with a mutation gate and a ``<substrate>.execute`` node.

    The node carries the action list and an idempotency key (an audit/gate handle, since GUI/web effects
    are not idempotency-deduped). The plan validates under the standard mutation rules (gate node present,
    idempotency key on the mutating node, fallback declared), so the generic runtime serves it. With
    ``parameterize=True`` the routine's variable fields become declared plan inputs bound at run time.
    """
    schema_props: dict[str, Any] = {}
    if parameterize:
        serialized, schema_props = parameterize_args(serialized, variable_keys)
    idempotency_key = f"{substrate}:{name}:{stable_id(substrate[:4], serialized)}"
    nodes = [
        PlanNode(
            id="mutation_gate",
            type="policy.check",
            policy=policy,
            input={"actions": serialized},
            on_fail="fallback_original_agent",
        ),
        PlanNode(
            id="execute",
            type="tool.call",
            tool=tool,
            mutability="external_side_effect",
            args={"actions": serialized, "idempotency_key": idempotency_key},
            output={"var": "result"},
            guards=[{"assert": "result.status != 'rejected'", "on_fail": "fallback_original_agent", "reason": f"{substrate}_safety_rejected"}],
        ),
    ]
    return ExecutionPlan(
        apiVersion="etchplan/v1alpha1",
        kind="ExecutionPlan",
        metadata=PlanMetadata(
            plan_id=f"plan_{substrate}_{name}",
            plan_version_id=stable_id("planver", {"name": name, "actions": serialized}),
            name=f"{substrate}_{name}",
            description=description,
            owner=f"{substrate}_automation",
            source_patterns=[],
            created_at=datetime.now(UTC).isoformat(),
        ),
        selector=PlanSelector(workflow=workflow or f"{substrate}_{name}", confidence_threshold=0.0),
        budget=PlanBudget(max_cost_usd=0.0, max_latency_ms=60000, max_tool_calls=2),
        inputs={"schema": {"type": "object", "properties": schema_props, "required": sorted(schema_props)}},
        nodes=nodes,
        outputs={
            "response": f"{substrate} routine {{{{ vars.result.status }}}}",
            "structured": {"status": "{{ vars.result.status }}", "executed": "{{ vars.result.executed }}"},
        },
        fallbacks={"fallback_original_agent": {"type": "agent.invoke", "agent": f"{substrate}_operator", "reason": "{{ runtime.last_guard_failure }}"}},
        runtime_policies=RuntimePolicy(),
    )
