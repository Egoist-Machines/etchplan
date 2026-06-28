# SPDX-License-Identifier: Apache-2.0
"""Generic ExecutionPlan interpreter with guards, gated mutations, fallback, and audit.

The executor dispatches on ``node.type`` only; domain behavior comes entirely
from the Registry bindings supplied by the caller (see
etchplan_actions.refund_functions.build_refund_registry for the sandbox refund
domain). Guards can only pass or fail, a failing guard routes to the node's
``on_fail`` fallback and never mutates state to make itself pass.
"""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from etchplan_core.ids import stable_id
from etchplan_core.schemas.audit import AuditRecord
from etchplan_core.schemas.plan import ExecutionPlan, PlanNode
from etchplan_store.repository import Repository

from etchplan_runtime.expressions import evaluate_guard
from etchplan_runtime.registry import PolicyViolation, Registry
from etchplan_runtime.templating import lookup_path, resolve_value

MODEL_NODE_TYPES = {"model.classifier", "model.generate", "model.extract"}
FUNCTION_NODE_TYPES = {"deterministic.function"} | MODEL_NODE_TYPES


class PlanExecutor:
    """Executes one ExecutionPlan against registered tool, function, and policy backends."""

    def __init__(
        self,
        plan: ExecutionPlan,
        tools: Any | None = None,
        repository: Repository | None = None,
        registry: Registry | None = None,
        fallback_agent: Callable[..., dict[str, Any]] | None = None,
        shadow: bool = False,
        comparator: Callable[[dict[str, Any], Any], bool] | None = None,
        require_approval: bool = False,
        canary: bool = False,
        canary_pct: int | None = None,
        harness: str | None = None,
        session_id: str | None = None,
        price_table: dict[str, float] | None = None,
    ) -> None:
        """Bind a plan to a registry (built from sandbox tools when not supplied).

        ``shadow`` runs the routine AND the fallback agent on every call, compares them, records the
        agreement, and serves the agent's answer (the routine is gathering trust evidence, not trusted yet).
        ``comparator(routine_result, agent_result) -> bool`` overrides the default structured-output match.
        ``require_approval`` refuses to serve a routine whose ``metadata.approval_status`` is not
        ``"approved"``, routing to the agent instead, the approve-to-trust gate. ``canary`` serves the
        routine to only a stable hash-based slice (``canary_pct``, defaulting to the plan's
        ``runtime_policies.canary_percentage``) of inputs and routes the rest to the agent, a gradual
        rollout."""
        self.plan = plan
        self.repository = repository
        self.fallback_agent = fallback_agent
        self.shadow = shadow
        self.comparator = comparator
        self.require_approval = require_approval
        self.canary = canary
        self.canary_pct = canary_pct
        # Savings-ledger context: the harness this serve ran under, the session it belongs to, and
        # an optional model price table (USD per 1M tokens) used to price a routine's own LLM cost.
        self.harness = harness
        self.session_id = session_id
        self.price_table = price_table
        if registry is None:
            if tools is None:
                raise ValueError("PlanExecutor needs a registry or sandbox tools")
            from etchplan_actions.refund_functions import build_refund_registry

            registry = build_refund_registry(tools)
        self.registry = registry
        self.vars: dict[str, Any] = {}
        self.audit_records: list[AuditRecord] = []
        self.last_guard_failure: str | None = None
        self.stats: dict[str, float] = {}

    def run(self, inputs: dict[str, Any]) -> dict[str, Any]:
        """Serve one request: enforce the approve-to-trust gate, run shadow comparison if enabled,
        otherwise execute the routine directly."""
        if self.require_approval and self.plan.metadata.approval_status != "approved":
            # Not trusted to serve yet: route to the agent (recorded distinctly, not as routine drift).
            self.audit_records = []
            self.stats = {"tool_calls": 0, "model_node_calls": 0, "wall_ms": 0.0}
            result = self._fallback("plan_not_approved", "approval_gate", inputs, record=False)
            result["served"] = "agent"
            return result
        if self.shadow:
            return self._run_shadow(inputs)
        if self.canary:
            return self._run_canary(inputs)
        return self._run_core(inputs)

    def _canary_percentage(self) -> int:
        """The effective canary band: the explicit override or the plan's policy default."""
        return self.canary_pct if self.canary_pct is not None else self.plan.runtime_policies.canary_percentage

    def _in_canary(self, inputs: dict[str, Any], pct: int) -> bool:
        """Decide canary membership by a STABLE hash of the input, the same input always takes the same
        path (so rollout is reproducible and idempotency-safe), and ~pct% of distinct inputs hit the routine."""
        if pct >= 100:
            return True
        if pct <= 0:
            return False
        digest = hashlib.sha256(json.dumps(inputs, sort_keys=True, default=str).encode("utf-8")).hexdigest()
        return int(digest, 16) % 100 < pct

    def _run_canary(self, inputs: dict[str, Any]) -> dict[str, Any]:
        """Gradual rollout: serve the routine for the canary slice of inputs, the agent for the rest."""
        pct = self._canary_percentage()
        if self._in_canary(inputs, pct):
            result = self._run_core(inputs)
            result["canary"] = {"in_band": True, "percentage": pct}
            return result
        self.audit_records = []
        self.stats = {"tool_calls": 0, "model_node_calls": 0, "wall_ms": 0.0}
        result = self._fallback("canary_holdback", "canary", inputs, record=False)
        result["served"] = "agent"
        result["canary"] = {"in_band": False, "percentage": pct}
        return result

    def _run_shadow(self, inputs: dict[str, Any]) -> dict[str, Any]:
        """Run the routine and the agent on the same input, compare, and serve the agent's answer.

        Shadow mode never trusts the routine for the served result, it accumulates agreement evidence
        (in the audit trail and plan stats) so an operator can later approve the routine to serve.
        """
        # Shadow runs do not count toward serving stats (the routine is not serving); the verdict is the
        # trust signal and is tallied separately in shadow_stats.
        routine_result = self._run_core(inputs, record=False)
        if self.fallback_agent is None:
            routine_result["shadow"] = {"verdict": "no_oracle", "routine_status": routine_result["status"]}
            return routine_result
        started = time.perf_counter()
        agent_result = self.fallback_agent(inputs, reason="shadow")
        agent_wall_ms = round((time.perf_counter() - started) * 1000.0, 3)
        verdict = self._shadow_verdict(routine_result, agent_result)
        self._audit("shadow", "shadow_compare", None, verdict, {"routine_status": routine_result["status"]})
        if self.repository is not None:
            self.repository.record_shadow(self.plan.metadata.plan_id, verdict)
            # Shadow is a real measured A/B: record the time delta as evidence of
            # potential (cost_saved stays an honest 0, the agent's answer served).
            self._record_saving("shadow", agent_wall_ms=agent_wall_ms)
        return {
            "status": "shadow",
            "served": "agent",
            "shadow": {"verdict": verdict, "routine_status": routine_result["status"], "agent_wall_ms": agent_wall_ms},
            "response": routine_result.get("response"),
            "structured": routine_result.get("structured"),
            "agent_result": agent_result,
            "audit": [record.model_dump(mode="json") for record in self.audit_records],
            "stats": dict(self.stats),
        }

    def _shadow_verdict(self, routine_result: dict[str, Any], agent_result: Any) -> str:
        """Classify routine-vs-agent agreement. Honest by construction: never claims a mismatch when the
        outputs are simply not comparable, it asks for a comparator instead."""
        if self.comparator is not None:
            return "match" if self.comparator(routine_result, agent_result) else "mismatch"
        if routine_result.get("status") != "success":
            return "routine_fell_back"
        routine_out = routine_result.get("structured")
        if isinstance(agent_result, dict) and "structured" in agent_result:
            return "match" if routine_out == agent_result["structured"] else "mismatch"
        return "uncomparable"

    def _run_core(self, inputs: dict[str, Any], record: bool = True) -> dict[str, Any]:
        """Execute nodes sequentially and return structured output or fallback details.

        ``record`` persists the serving outcome to plan_stats; shadow mode passes ``record=False`` so only
        real serves count toward ROI/drift."""
        self.vars = {}
        self.audit_records = []
        self.last_guard_failure = None
        self.stats = {"tool_calls": 0, "model_node_calls": 0, "wall_ms": 0.0}
        context = {"inputs": inputs, "vars": self.vars, "runtime": {}}
        if self._drift_disabled():
            # Drift kill-switch: the plan's measured fallback rate breached its
            # policy ceiling, so route everything to the original agent. This
            # skip is not recorded as a fallback (it would self-reinforce).
            return self._fallback("plan_disabled_by_drift_policy", "drift_policy", inputs, record=False)
        started = time.perf_counter()
        try:
            for node in self.plan.nodes:
                try:
                    output = self._run_node(node, context)
                    if node.output.get("var"):
                        self.vars[node.output["var"]] = output
                    failure = self._failing_guard(node, context)
                    if failure is not None:
                        reason, on_fail = failure
                        recovery = self._recovery_result(on_fail, reason, context)
                        if recovery is not None:
                            if record:
                                self._record_run("recovered")
                            return recovery
                        return self._fallback(reason, node.id, inputs, record=record)
                except Exception as exc:  # includes PolicyViolation from gates
                    return self._fallback(str(exc), node.id, inputs, record=record)
            # Stamp wall time BEFORE building the result/saving so both see the real
            # elapsed (the finally below is the safety net for fallback/error paths).
            self.stats["wall_ms"] = round((time.perf_counter() - started) * 1000.0, 3)
            result = self._success_result(context)
            if record:
                self._record_run("success")
                self._record_saving("routine")
            return result
        finally:
            self.stats["wall_ms"] = round((time.perf_counter() - started) * 1000.0, 3)

    def _drift_disabled(self) -> bool:
        """Check the repository's measured stats against the plan's fallback ceiling."""
        if self.repository is None:
            return False
        return self.repository.plan_drift_disabled(self.plan.metadata.plan_id, self.plan.runtime_policies.max_fallback_rate)

    def _record_run(self, status: str) -> None:
        """Persist one run outcome for ROI and drift tracking when storage is bound."""
        if self.repository is not None:
            self.repository.record_plan_run(self.plan.metadata.plan_id, status)

    def _record_saving(self, served: str, agent_wall_ms: float | None = None) -> None:
        """Persist one serve's money/time savings to the ledger when storage is bound.

        ``served`` is "routine" for a realized serve or "shadow" for a shadow comparison
        (``agent_wall_ms`` = the measured agent wall time). Computed from the plan's baseline anchor
        and this run's measured stats, never invents a dollar figure it cannot support (see
        etchplan_runtime.savings)."""
        if self.repository is None:
            return
        from etchplan_runtime.savings import compute_saving

        saving = compute_saving(
            self.plan,
            self.stats,
            served=served,
            agent_wall_ms=agent_wall_ms,
            model_backend=getattr(self.registry, "model_backend", None),
            price_table=self.price_table,
            harness=self.harness,
            session_id=self.session_id,
        )
        self.repository.record_run_savings(saving)

    def _run_node(self, node: PlanNode, context: dict[str, Any]) -> Any:
        """Dispatch one node by type through the registry."""
        if node.type == "control.foreach":
            return self._run_foreach(node, context)
        args = resolve_value(node.args, context)
        if node.type == "tool.call":
            result = self.registry.call_tool(node.tool, args, mode=node.mode)
            self.stats["tool_calls"] += 1
            self._audit(node.id, node.tool or node.id, args.get("idempotency_key"), "success", _compact(result), mode=node.mode)
            return result
        if node.type in MODEL_NODE_TYPES:
            self.stats["model_node_calls"] += 1
            backend = self.registry.model_backend
            func_name = node.function or node.id
            has_function = func_name in self.registry.functions
            # model.extract prefers the backend when present (LLM extraction),
            # falling back to a registered function (regex extract_slots). classifier/
            # generate prefer a registered deterministic function (the refund domain
            # binds them); otherwise use the backend, this is how per-task-JIT
            # generated model nodes, which register no function, hit the real LLM.
            if node.type == "model.extract":
                if backend is not None:
                    return self._run_model_node(node, args, backend)
                return self.registry.call_function(func_name, args)
            if has_function:
                return self.registry.call_function(func_name, args)
            if backend is not None:
                return self._run_model_node(node, args, backend)
            return self.registry.call_function(func_name, args)
        if node.type in FUNCTION_NODE_TYPES:
            return self.registry.call_function(node.function or node.id, args)
        if node.type == "template.render":
            return self.registry.render_template(node.template, args)
        if node.type == "policy.check":
            self._check_policy(node, context)
            return None
        raise ValueError(f"unsupported node type: {node.type}")

    def _run_foreach(self, node: PlanNode, context: dict[str, Any]) -> list[dict[str, Any]]:
        """Run a node's body once per item of a resolved collection; collect per-item outputs.

        ``input.collection`` resolves to a list; each item is bound at ``input.item_var``
        in a child scope (= outer vars + the item, isolated across iterations) and the
        body's nodes run in order, their output vars visible to later body nodes. The
        loop is bounded by ``input.max_iterations`` (default 100) so a compiled plan
        cannot iterate unboundedly. A body guard failure or exception aborts the whole
        plan (caught by ``run`` → fallback), exactly like a top-level node failure.
        Returns a list of per-item dicts (one entry per body output var), which the
        caller assigns to the foreach node's own output var for a downstream reduce.
        """
        spec = node.input or {}
        collection = resolve_value(spec.get("collection"), context)
        item_var = spec.get("item_var", "item")
        max_iter = int(spec.get("max_iterations", 100) or 100)
        body_vars = [sub.output["var"] for sub in node.body if sub.output.get("var")]
        collected: list[dict[str, Any]] = []
        if not isinstance(collection, list):
            return collected
        for index, item in enumerate(collection):
            if index >= max_iter:
                break
            child_vars = dict(context["vars"])
            child_vars[item_var] = item
            child_vars["loop_index"] = index
            child_context = {"inputs": context["inputs"], "vars": child_vars, "runtime": context["runtime"]}
            for sub in node.body:
                output = self._run_node(sub, child_context)
                if sub.output.get("var"):
                    child_vars[sub.output["var"]] = output
                failure = self._failing_guard(sub, child_context)
                if failure is not None:
                    raise RuntimeError(failure[0])
            collected.append({var: child_vars.get(var) for var in body_vars})
        return collected

    def _run_model_node(self, node: PlanNode, args: dict[str, Any], backend: Any) -> Any:
        """Service a partial-LLM node via the model backend, by node type."""
        if node.type == "model.extract":
            return backend.extract(args.get("text", ""), args.get("schema", {}))
        if node.type == "model.classifier":
            return backend.classify(args.get("text", args.get("prompt", "")), args.get("labels", []))
        return backend.generate(args.get("prompt", args.get("draft", "")))

    def _check_policy(self, node: PlanNode, context: dict[str, Any]) -> None:
        """Evaluate predicate-based gates inline or delegate to a registered policy."""
        predicates = node.input.get("predicates")
        if predicates is not None:
            for predicate in predicates:
                if not evaluate_guard(predicate, context):
                    raise PolicyViolation(f"{node.id}_blocked: {predicate}")
            return
        self.registry.check_policy(node.policy, resolve_value(node.input, context))

    def _failing_guard(self, node: PlanNode, context: dict[str, Any]) -> tuple[str, str] | None:
        """Return (reason, on_fail) for the first failing guard, or None when all pass."""
        for guard in node.guards:
            expression = guard.get("assert", "")
            if evaluate_guard(expression, context):
                continue
            reason = guard.get("reason")
            if reason is None and guard.get("reason_from"):
                resolved = lookup_path(str(guard["reason_from"]), context)
                reason = str(resolved) if resolved is not None else None
            return reason or f"guard_failed: {expression}", guard.get("on_fail", "fallback_original_agent")
        return None

    def _recovery_result(self, on_fail: str, reason: str, context: dict[str, Any]) -> dict[str, Any] | None:
        """Finish with a declared return-type fallback (e.g. unpolished template) when routed."""
        fallback = self.plan.fallbacks.get(on_fail)
        if not fallback or fallback.get("type") != "return":
            return None
        self._audit("recovery", on_fail, None, "recovered", {"reason": reason})
        result = self._success_result(context)
        result["response"] = resolve_value(fallback.get("value"), context)
        result["recovery"] = {"fallback": on_fail, "reason": reason}
        return result

    def _success_result(self, context: dict[str, Any]) -> dict[str, Any]:
        """Render plan outputs after all nodes pass."""
        outputs = self.plan.outputs
        return {
            "status": "success",
            "response": resolve_value(outputs.get("response"), context),
            "structured": resolve_value(outputs.get("structured", {}), context),
            "audit": [record.model_dump(mode="json") for record in self.audit_records],
            "stats": dict(self.stats),
        }

    def _fallback(self, reason: str, node_id: str, inputs: dict[str, Any], record: bool = True) -> dict[str, Any]:
        """Audit the fallback and invoke the original agent when one is bound."""
        self.last_guard_failure = reason
        self._audit(node_id, "fallback_original_agent", None, "fallback", {"reason": reason})
        if record:
            self._record_run("fallback")
        fallback_decl = self.plan.fallbacks.get("fallback_original_agent") or {}
        result: dict[str, Any] = {
            "status": "fallback",
            "reason": reason,
            "agent": fallback_decl.get("agent") or "support_agent_baseline",
            "inputs": inputs,
            "audit": [record_.model_dump(mode="json") for record_ in self.audit_records],
            "stats": dict(self.stats),
        }
        if self.fallback_agent is not None:
            started = time.perf_counter()
            result["agent_result"] = self.fallback_agent(inputs, reason=reason)
            result["fallback_wall_ms"] = round((time.perf_counter() - started) * 1000.0, 3)
        return result

    def _audit(self, node_id: str, action: str, key: str | None, status: str, output: dict[str, Any], mode: str | None = None) -> None:
        """Create and optionally persist an audit record for a runtime action."""
        record = AuditRecord(
            audit_id=stable_id("aud", {"plan": self.plan.metadata.plan_id, "node": node_id, "action": action, "key": key, "output": output}),
            plan_id=self.plan.metadata.plan_id,
            node_id=node_id,
            action=action if mode is None else f"{action}[{mode}]",
            idempotency_key=key,
            status=status,
            output=output,
        )
        self.audit_records.append(record)
        if self.repository is not None:
            self.repository.record_audit(record)


def _compact(result: Any) -> dict[str, Any]:
    """Reduce a node result to an audit-safe dictionary."""
    if isinstance(result, dict):
        return {key: value for key, value in result.items() if not isinstance(value, (dict, list))}
    return {"value": str(result)[:200]}


def write_audit_jsonl(result: dict[str, Any], path: Path) -> None:
    """Write runtime audit records to JSONL for local inspection."""
    with path.open("w", encoding="utf-8") as handle:
        for record in result.get("audit", []):
            handle.write(json.dumps(record, sort_keys=True) + "\n")
