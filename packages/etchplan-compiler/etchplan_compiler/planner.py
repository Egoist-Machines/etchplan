# SPDX-License-Identifier: Apache-2.0
"""Pattern-to-plan synthesis: emit ExecutionPlan nodes from mined steps and bindings.

The compiler consumes only what mining derived from traces, step sequence,
argument bindings, slot bindings, and learned guards, and contains no
domain-specific node sequences. Domain behavior binds at runtime through the
Registry. Synthesis fails loudly (PlanSynthesisError) when an argument cannot
be bound from observed data-flow instead of guessing.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from typing import Any

from etchplan_core.ids import stable_id
from etchplan_core.schemas.pattern import Pattern, PatternStep
from etchplan_core.schemas.plan import ExecutionPlan, PlanBudget, PlanMetadata, PlanNode, PlanSelector
from etchplan_core.schemas.policy import RuntimePolicy

SKIPPED_EVENT_KINDS = {"user_message", "agent_message", "system_message", "fallback_invocation", "session_start", "session_end", "error"}
TOOL_EVENT_KINDS = {"tool_call", "api_request", "browser_action", "db_query", "db_mutation"}
SLOT_TOKEN_RE = re.compile(r"\{\{([a-z][a-z0-9_]*?)_(\d+)\}\}")
RESPONSE_PATHS = ("message", "text")


class PlanSynthesisError(ValueError):
    """Raised when a mined pattern cannot be synthesized into an executable plan."""


def compile_pattern(pattern: Pattern, llm_extraction: bool = False) -> ExecutionPlan:
    """Synthesize a guarded ExecutionPlan from a mined pattern.

    With ``llm_extraction``, parameters drawn from the user message are pulled by
    a schema-constrained ``model.extract`` partial-LLM node (the paper's strong
    form: LLM only at extraction, rest deterministic) instead of the regex
    ``extract_slots`` node, so one compiled plan handles NL task variation.
    """
    unbound = [arg for arg in pattern.metadata.get("unbound_args", []) if not arg.endswith(".idempotency_key")]
    if unbound:
        raise PlanSynthesisError(f"pattern has unbindable arguments: {unbound}")
    synthesis = _Synthesis(pattern, llm_extraction=llm_extraction)
    nodes = synthesis.build_nodes()
    if not any(node.type == "tool.call" for node in nodes):
        raise PlanSynthesisError("pattern contains no executable tool steps")
    refundish = "refund" in pattern.workflow_hint
    return ExecutionPlan(
        apiVersion="etchplan/v1alpha1",
        kind="ExecutionPlan",
        metadata=PlanMetadata(
            plan_id="plan_refund_fast_path" if refundish else stable_id("plan", pattern.pattern_id),
            plan_version_id=stable_id("planver", {"pattern_id": pattern.pattern_id, "support": pattern.support}),
            name=f"{pattern.workflow_hint}_fast_path",
            description=(
                f"Synthesized from pattern {pattern.pattern_id} "
                f"(support {pattern.support}, success rate {pattern.success_rate:.3f}) with learned guards and original-agent fallback."
            ),
            source_patterns=[pattern.pattern_id],
            created_at=datetime.now(UTC).isoformat(),
            # Baseline counterfactual: the original agent's recorded averages for this
            # workflow, carried so the runtime can compute per-serve savings. These are
            # averages over the actual mined traces -> provenance "recorded".
            baseline_cost_usd=pattern.avg_cost_usd,
            baseline_latency_ms=pattern.avg_latency_ms,
            baseline_provenance="recorded",
        ),
        selector=PlanSelector(
            workflow=pattern.workflow_hint,
            input_predicates=[],
            confidence_threshold=synthesis.classifier_threshold or 0.8,
        ),
        budget=PlanBudget(max_cost_usd=0.015, max_latency_ms=2000, max_tool_calls=synthesis.tool_node_count + 1),
        inputs={
            "schema": {
                "type": "object",
                "required": sorted(synthesis.plan_inputs),
                "properties": {name: {"type": "string"} for name in sorted(synthesis.plan_inputs)},
            }
        },
        state_requirements={"required_resources": sorted(synthesis.namespaces)},
        nodes=nodes,
        outputs=synthesis.build_outputs(),
        fallbacks={
            "fallback_original_agent": {
                "type": "agent.invoke",
                "agent": "support_agent_baseline",
                "reason": "{{ runtime.last_guard_failure }}",
            }
        },
        runtime_policies=RuntimePolicy(),
    )


class _Synthesis:
    """Holds the working state for synthesizing one pattern into plan nodes."""

    def __init__(self, pattern: Pattern, llm_extraction: bool = False) -> None:
        self.pattern = pattern
        self.llm_extraction = llm_extraction
        self.slot_bindings: dict[str, str] = dict(pattern.metadata.get("slot_bindings", {}))
        self.learned_guards: list[dict[str, Any]] = list(pattern.metadata.get("learned_guards", []))
        self.var_by_position: dict[int, str] = {}
        self.plan_inputs: set[str] = set()
        self.namespaces: set[str] = set()
        self.extracted_slots: set[str] = set()
        self.classifier_threshold: float | None = None
        self.tool_node_count = 0
        self._used_vars: set[str] = set()
        self._assign_vars()

    def _assign_vars(self) -> None:
        """Assign a stable output variable name to every non-skipped step."""
        for step in self.pattern.steps:
            if step.event_kind in SKIPPED_EVENT_KINDS:
                continue
            base = re.sub(r"[^0-9a-zA-Z]+", "_", step.name).strip("_").lower() or f"step_{step.position}"
            var = base
            suffix = 2
            while var in self._used_vars:
                var = f"{base}_{suffix}"
                suffix += 1
            self._used_vars.add(var)
            self.var_by_position[step.position] = var

    def build_nodes(self) -> list[PlanNode]:
        """Emit plan nodes for every executable step, with guards and a mutation gate."""
        nodes: list[PlanNode] = []
        gate_inserted = False
        for step in self.pattern.steps:
            if step.event_kind in SKIPPED_EVENT_KINDS:
                continue
            args = self._bind_args(step)
            self._ensure_extract_node(nodes, args)
            node = self._build_node(step, args)
            if node is None:
                continue
            if node.is_mutating_live() and not gate_inserted:
                nodes.append(self._mutation_gate())
                gate_inserted = True
            nodes.append(node)
        return nodes

    def _build_node(self, step: PatternStep, args: dict[str, Any]) -> PlanNode | None:
        """Build one plan node from a pattern step."""
        var = self.var_by_position[step.position]
        guards = self._guards_for(step, var)
        if step.event_kind in TOOL_EVENT_KINDS:
            if step.is_mutating and step.mode != "dry_run" and not step.idempotency_supported:
                raise PlanSynthesisError(
                    f"step {step.position} ({step.name}) is a live mutation without idempotency support; refusing to compile"
                )
            self.tool_node_count += 1
            self.namespaces.add(step.name.split(".")[0])
            return PlanNode(
                id=var,
                type="tool.call",
                tool=step.name,
                mode=step.mode,
                mutability=step.mutability,
                args=args,
                output={"var": var},
                guards=guards,
            )
        if step.event_kind == "llm_call_end":
            return self._build_model_node(step, var, args, guards)
        if step.event_kind in {"policy_check", "validation_check"}:
            return PlanNode(
                id=var,
                type="deterministic.function",
                function=step.name,
                args=args,
                output={"var": var},
                guards=guards,
            )
        return None

    def _build_model_node(self, step: PatternStep, var: str, args: dict[str, Any], guards: list[dict[str, Any]]) -> PlanNode:
        """Choose a deterministic replacement for an observed LLM step.

        An LLM step whose output feeds later steps through a known scalar path
        is replaced by a deterministic template; an LLM step gated by a learned
        confidence threshold stays a (sandboxed) classifier; anything else
        stays a generic model node with its observed name.
        """
        if self._known_output_paths(step.position):
            return PlanNode(id=var, type="template.render", template=step.name, args=args, output={"var": var}, guards=guards)
        if any(g["step_position"] == step.position and g["kind"] == "min_threshold" for g in self.learned_guards):
            return PlanNode(id=var, type="model.classifier", function=step.name, args=args, output={"var": var}, guards=guards)
        return PlanNode(id=var, type="model.generate", function=step.name, args=args, output={"var": var}, guards=guards)

    def _bind_args(self, step: PatternStep) -> dict[str, Any]:
        """Resolve every argument of a step from its mined binding."""
        bound: dict[str, Any] = {}
        for key, exemplar in step.args_template.items():
            binding = step.arg_bindings.get(key)
            if binding is None:
                if key == "idempotency_key":
                    continue  # synthesized below from the request's bound arguments
                raise PlanSynthesisError(f"step {step.position} ({step.name}) argument {key!r} has no binding")
            bound[key] = self._render_binding(binding, exemplar, step)
        if "idempotency_key" in step.args_template and "idempotency_key" not in bound:
            # Idempotency keys are runtime-generated recipes, not data flow:
            # observed keys often embed per-request unique parts. Derive a
            # deterministic key from the step's other bound arguments instead.
            parts = [str(bound[key]) for key in sorted(bound) if isinstance(bound[key], str)]
            bound["idempotency_key"] = ":".join([step.name, *parts]) if parts else f"{step.name}:static"
        return bound

    def _render_binding(self, binding: str, exemplar: Any, step: PatternStep) -> Any:
        """Convert one binding descriptor into a plan argument value or template."""
        if binding.startswith("const:"):
            return json.loads(binding[len("const:"):])
        if binding == "input:message":
            self.plan_inputs.add("user_message")
            return "{{ inputs.user_message }}"
        if binding.startswith("extract:"):
            slot = binding.split(":", 1)[1]
            self.plan_inputs.add("user_message")
            self.extracted_slots.add(slot)
            return f"{{{{ vars.extracted.{slot} }}}}"
        if binding.startswith("ambient:"):
            slot = binding.split(":", 1)[1]
            self.plan_inputs.add(slot)
            return f"{{{{ inputs.{slot} }}}}"
        if binding.startswith("flow:"):
            return self._flow_reference(binding)
        if binding == "template":
            return self._rewrite_tokens(exemplar, step)
        raise PlanSynthesisError(f"unknown binding descriptor: {binding!r}")

    def _flow_reference(self, binding: str) -> str:
        """Translate ``flow:<step_index>:<output_path>`` into a vars template."""
        _, index, path = binding.split(":", 2)
        position = int(index) + 1
        var = self.var_by_position.get(position)
        if var is None:
            raise PlanSynthesisError(f"flow binding references skipped step: {binding!r}")
        return f"{{{{ vars.{var}.{path} }}}}"

    def _rewrite_tokens(self, exemplar: Any, step: PatternStep) -> Any:
        """Rewrite slot tokens inside a composite string using mined slot bindings."""
        if not isinstance(exemplar, str):
            raise PlanSynthesisError(f"composite binding on non-string argument in step {step.position}")

        def replace(match: re.Match[str]) -> str:
            slot = match.group(1)
            binding = self.slot_bindings.get(slot)
            if binding is None:
                raise PlanSynthesisError(f"slot {slot!r} in step {step.position} has no binding")
            rendered = self._render_binding(binding, match.group(0), step)
            if not isinstance(rendered, str):
                raise PlanSynthesisError(f"slot {slot!r} binding is not template-safe")
            return rendered

        return SLOT_TOKEN_RE.sub(replace, exemplar)

    def _ensure_extract_node(self, nodes: list[PlanNode], args: dict[str, Any]) -> None:
        """Insert the slot-extraction node (regex or partial-LLM) before its first consumer."""
        del args
        if not self.extracted_slots:
            return
        if any(node.id in {"extract_slots", "extract"} for node in nodes):
            return
        self.plan_inputs.add("user_message")
        slots = sorted(self.extracted_slots)
        null_guards = [
            {"assert": f"extracted.{slot} != null", "reason": f"missing_slot:{slot}", "on_fail": "fallback_original_agent"}
            for slot in slots
        ]
        if self.llm_extraction:
            # Partial-LLM node: extract task params from the NL instruction,
            # guarded by extraction confidence (low confidence → original agent).
            nodes.append(
                PlanNode(
                    id="extract",
                    type="model.extract",
                    function="extract_slots",  # deterministic fallback when no model backend is bound
                    args={"text": "{{ inputs.user_message }}", "schema": {"fields": slots}},
                    output={"var": "extracted"},
                    guards=[
                        {"assert": "extracted.confidence >= 0.7", "reason": "low_extraction_confidence", "on_fail": "fallback_original_agent"},
                        *null_guards,
                    ],
                )
            )
            return
        nodes.append(
            PlanNode(
                id="extract_slots",
                type="deterministic.function",
                function="extract_slots",
                args={"text": "{{ inputs.user_message }}"},
                output={"var": "extracted"},
                guards=null_guards,
            )
        )

    def _guards_for(self, step: PatternStep, var: str) -> list[dict[str, Any]]:
        """Turn learned bool/threshold invariants for this step into node guards."""
        guards: list[dict[str, Any]] = []
        for learned in self.learned_guards:
            if learned["step_position"] != step.position:
                continue
            field = learned["field"]
            kind = learned["kind"]
            guard: dict[str, Any] = {"on_fail": "fallback_original_agent"}
            if kind == "bool":
                guard["assert"] = f"{var}.{field} == {str(bool(learned['expected'])).lower()}"
                if learned.get("reason_field"):
                    guard["reason_from"] = f"{var}.{learned['reason_field']}"
            elif kind == "min_threshold":
                guard["assert"] = f"{var}.{field} >= {learned['threshold']}"
                guard["reason"] = f"low_{field}:{step.name}"
                if self.classifier_threshold is None and field == "confidence":
                    self.classifier_threshold = float(learned["threshold"])
            elif kind == "max_threshold":
                guard["assert"] = f"{var}.{field} <= {learned['threshold']}"
                guard["reason"] = f"high_{field}:{step.name}"
            else:
                continue  # categorical invariants are enforced by the mutation gate
            guards.append(guard)
        return guards

    def _mutation_gate(self) -> PlanNode:
        """Build the gate node re-asserting every learned invariant before live writes."""
        predicates: list[str] = []
        for learned in self.learned_guards:
            var = self.var_by_position.get(learned["step_position"])
            if var is None:
                continue
            field = learned["field"]
            if learned["kind"] == "bool":
                predicates.append(f"{var}.{field} == {str(bool(learned['expected'])).lower()}")
            elif learned["kind"] == "min_threshold":
                predicates.append(f"{var}.{field} >= {learned['threshold']}")
            elif learned["kind"] == "max_threshold":
                predicates.append(f"{var}.{field} <= {learned['threshold']}")
            elif learned["kind"] == "categorical":
                predicates.append(f"{var}.{field} in {json.dumps(learned['safe_values'])}")
        return PlanNode(
            id="mutation_gate",
            type="policy.check",
            policy="learned_invariants_v1",
            input={"predicates": predicates},
            on_fail="fallback_original_agent",
        )

    def _known_output_paths(self, position: int) -> list[str]:
        """Return output paths of a step that later steps consume via flow bindings."""
        paths = []
        for step in self.pattern.steps:
            for binding in list(step.arg_bindings.values()) + list(self.slot_bindings.values()):
                if binding.startswith("flow:"):
                    _, index, path = binding.split(":", 2)
                    if int(index) + 1 == position:
                        paths.append(path)
        return paths

    def build_outputs(self) -> dict[str, Any]:
        """Build response and structured outputs from known data flow."""
        response = None
        for step in reversed(self.pattern.steps):
            if step.event_kind != "llm_call_end":
                continue
            var = self.var_by_position.get(step.position)
            if var is None:
                continue
            for path in self._known_output_paths(step.position):
                if path in RESPONSE_PATHS:
                    response = f"{{{{ vars.{var}.{path} }}}}"
                    break
            if response:
                break
        structured: dict[str, Any] = {}
        for slot in sorted(self.extracted_slots):
            structured[slot] = f"{{{{ vars.extracted.{slot} }}}}"
        for step in self.pattern.steps:
            if not (step.is_mutating and step.mode != "dry_run"):
                continue
            var = self.var_by_position.get(step.position)
            if var is None:
                continue
            for key in step.args_template:
                if key != "idempotency_key" and key in step.arg_bindings:
                    structured.setdefault(key, self._render_binding(step.arg_bindings[key], step.args_template[key], step))
            for path in self._known_output_paths(step.position):
                structured.setdefault(path.split(".")[-1], f"{{{{ vars.{var}.{path} }}}}")
        return {"response": response, "structured": structured}
