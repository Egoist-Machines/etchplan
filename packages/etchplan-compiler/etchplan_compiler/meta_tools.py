# SPDX-License-Identifier: Apache-2.0
"""Meta-tool boundary detection over a mined pattern.

A *meta-tool* bundles a contiguous run of steps where each step after the first consumes a
value produced by an earlier step IN the run (a data-flow-connected pipeline). Such a run can
be invoked as a single deterministic call: the caller (the agent) supplies the run's external
inputs, and the intermediate arguments are computed internally, bypassing per-step reasoning.

This recovers value from workflows that do NOT fully compile into a zero-call routine, the
free-text glue stays with the agent while the structured, data-flow-connected sub-sequences
become callable bundles. Detection relies on `flow:` bindings, so (like the full compiler) it
needs real captured tool OUTPUTS to see the data flow; a shape-blind capture yields no spans.
"""

from __future__ import annotations

from typing import Any

from etchplan_core.ids import stable_id
from etchplan_core.schemas.pattern import Pattern, PatternStep
from etchplan_core.schemas.plan import ExecutionPlan

from etchplan_compiler.planner import TOOL_EVENT_KINDS, compile_pattern

# Binding kinds the meta-tool's CALLER must supply at invocation (vs. ``const`` = fixed, and
# ``flow`` within the span = computed internally). ``template`` resolves from slots internally.
_CALLER_SUPPLIED_PREFIXES = ("ambient:", "input:", "extract:")

# A meta-tool must be DETERMINISTIC (zero model calls), so it bundles only tool calls and
# deterministic functions. An LLM/model step (``llm_call_end``) is a hard boundary: it is agent
# reasoning, not bundleable; its output becomes a caller-supplied parameter of the next bundle.
_BUNDLEABLE_KINDS = set(TOOL_EVENT_KINDS) | {"policy_check", "validation_check"}


def _bundleable(step: PatternStep) -> bool:
    """True when a step is deterministically executable inside a zero-model-call bundle."""
    return step.event_kind in _BUNDLEABLE_KINDS


def _flow_predecessors(step: PatternStep) -> set[int]:
    """Return the 0-based pattern step indices this step's args flow from (``flow:<idx>:...``)."""
    preds: set[int] = set()
    for binding in step.arg_bindings.values():
        parts = binding.split(":")
        if binding.startswith("flow:") and len(parts) >= 2 and parts[1].isdigit():
            preds.add(int(parts[1]))
    return preds


def _fully_bound(step: PatternStep) -> bool:
    """True when every argument resolves (no free-text/unbound key), so the step is safe to bridge."""
    return all(key in step.arg_bindings for key in step.args_template if key != "idempotency_key")


def _span_signature(steps: list[PatternStep], start: int, end: int) -> dict[str, int]:
    """Tally how a span's arguments resolve: internal data-flow vs. caller-supplied params vs. consts."""
    internal_flows = params = consts = 0
    for idx in range(start, end + 1):
        step = steps[idx]
        for key, binding in step.arg_bindings.items():
            if key == "idempotency_key":
                continue
            if binding.startswith("flow:"):
                parts = binding.split(":")
                pred = int(parts[1]) if len(parts) >= 2 and parts[1].isdigit() else -1
                if start <= pred < idx:
                    internal_flows += 1  # produced inside the bundle, the agent never reasons about it
                else:
                    params += 1  # flows from before the span, the caller supplies it
            elif binding.startswith("const:"):
                consts += 1
            elif binding.startswith(_CALLER_SUPPLIED_PREFIXES):
                params += 1
        # Args with no binding at all are free-text/unbound, also caller-supplied params.
        params += sum(1 for key in step.args_template if key != "idempotency_key" and key not in step.arg_bindings)
    return {"internal_flows": internal_flows, "params": params, "consts": consts}


def _span_flow_evidence(steps: list[PatternStep], start: int, end: int, flow_evidence: dict[str, Any]) -> dict[str, int]:
    """Classify a span's INTERNAL data flows by value-distinctness across the mined occurrences.

    ``varying_flows`` took >1 distinct source value (a genuine data dependency); ``constant_flows``
    never varied (distinctness 1, observationally a constant, not evidence the bundle generalizes);
    ``unknown_flows`` have a flow binding but no recorded evidence (e.g. a slot/template flow). A span
    with internal flows but zero ``varying_flows`` is a candidate whose "data flow" may be illusory.
    """
    varying = constant = unknown = 0
    for idx in range(start, end + 1):
        for key, binding in steps[idx].arg_bindings.items():
            if key == "idempotency_key" or not binding.startswith("flow:"):
                continue
            parts = binding.split(":")
            pred = int(parts[1]) if len(parts) >= 2 and parts[1].isdigit() else -1
            if not (start <= pred < idx):
                continue  # external flow (a caller param), not an internal data flow
            distinct = flow_evidence.get(str(idx), {}).get(key)
            if distinct is None:
                unknown += 1
            elif distinct > 1:
                varying += 1
            else:
                constant += 1
    return {"varying_flows": varying, "constant_flows": constant, "unknown_flows": unknown}


def detect_meta_tool_spans(pattern: Pattern, min_steps: int = 2, max_bridge: int = 2) -> list[dict[str, Any]]:
    """Find maximal data-flow-connected contiguous step spans (>= ``min_steps``) in a pattern.

    Each returned span is a meta-tool candidate: a run anchored by data flow (each connected step
    consumes an in-span predecessor's output) that may **bridge** over up to ``max_bridge``
    consecutive *fully-bound* steps (no free-text args) when a later step reconnects to the span,     so an intervening reasoning/policy step doesn't fragment an otherwise-bundleable pipeline. A
    step with an unbound free-text argument is a hard boundary (the bundle can't run past it).
    Returns ``{start, end, n_steps, internal_flows, params, consts, has_mutation, varying_flows,
    constant_flows, unknown_flows}`` dicts, the last three classify the internal flows by whether
    their source value actually varied across the mined occurrences (genuine flow vs. observed-constant).
    """
    steps = pattern.steps
    flow_evidence = pattern.metadata.get("flow_evidence", {})
    spans: list[dict[str, Any]] = []
    index = 0
    total = len(steps)
    while index < total:
        if not _bundleable(steps[index]):  # a span must be anchored by a deterministic step
            index += 1
            continue
        reach = index  # connectivity window (includes tentative bridges)
        last_connected = index  # last step actually joined by data flow, the span's true end
        probe = index + 1
        while probe < total:
            step = steps[probe]
            if not _bundleable(step):
                break  # LLM/model or non-executable step -> hard boundary (a bundle is deterministic)
            if any(index <= pred <= reach for pred in _flow_predecessors(step)):
                reach = last_connected = probe  # consumes an in-span output -> joins the span
            elif _fully_bound(step) and probe - last_connected <= max_bridge:
                reach = probe  # tentative bridge: keep the window open in case a later step reconnects
            else:
                break  # free-text/unbound step, or the bridge gap is too wide -> hard boundary
            probe += 1
        if last_connected - index + 1 >= min_steps:
            spans.append({
                "start_index": index,
                "end_index": last_connected,
                "start": steps[index].name,
                "end": steps[last_connected].name,
                "n_steps": last_connected - index + 1,
                "has_mutation": any(steps[k].is_mutating for k in range(index, last_connected + 1)),
                **_span_signature(steps, index, last_connected),
                **_span_flow_evidence(steps, index, last_connected, flow_evidence),
            })
            index = last_connected + 1
        else:
            index += 1
    return spans


def compile_meta_tool(pattern: Pattern, start: int, end: int) -> tuple[ExecutionPlan, dict[str, Any]]:
    """Compile a detected span ``[start..end]`` into a runnable meta-tool ExecutionPlan.

    Bindings are re-targeted for a standalone bundle: a ``flow:`` from a step OUTSIDE the span and
    any free-text/unbound argument become caller-supplied **input parameters**; in-span flows stay
    internal (the planner resolves them by step position, which is preserved by slicing). Returns
    ``(plan, signature)`` where the signature lists what it bundles and the params the caller fills.
    """
    span_steps: list[PatternStep] = []
    for idx in range(start, end + 1):
        step = pattern.steps[idx].model_copy(deep=True)
        bindings = dict(step.arg_bindings)
        for key, binding in list(bindings.items()):
            if binding.startswith("flow:"):
                parts = binding.split(":")
                producer = int(parts[1]) if len(parts) >= 2 and parts[1].isdigit() else -1
                if not (start <= producer <= end):  # flows from before the span -> caller supplies it
                    bindings[key] = f"ambient:{key}"
        for key in step.args_template:  # free-text / unbound args -> caller supplies them too
            if key != "idempotency_key" and key not in bindings:
                bindings[key] = f"ambient:{key}"
        step.arg_bindings = bindings
        span_steps.append(step)

    sub = pattern.model_copy(deep=True)
    sub.steps = span_steps
    sub.metadata = dict(pattern.metadata)
    sub.metadata["unbound_args"] = []  # everything is now bound or promoted to an input
    sub.workflow_hint = f"metatool_{pattern.workflow_hint}"

    plan = compile_pattern(sub)
    span_id = stable_id("metatool", {"pattern": pattern.pattern_id, "start": start, "end": end})
    plan.metadata.plan_id = span_id
    plan.metadata.name = f"metatool__{span_steps[0].name}__{span_steps[-1].name}"
    # A bundle returns its terminal step's output to the caller. The default output builder only
    # surfaces mutation results, so expose the last node's output var as the meta-tool's result.
    terminal_var = next((node.output.get("var") for node in reversed(plan.nodes) if node.output.get("var")), None)
    if terminal_var:
        structured = dict(plan.outputs.get("structured", {}))
        structured.setdefault(terminal_var, f"{{{{ vars.{terminal_var} }}}}")
        plan.outputs = {**plan.outputs, "structured": structured}
    signature = {
        "plan_id": span_id,
        "name": plan.metadata.name,
        "bundles": [step.name for step in span_steps],
        "params": sorted(plan.inputs.get("schema", {}).get("required", [])),
        "n_steps": len(span_steps),
    }
    return plan, signature
