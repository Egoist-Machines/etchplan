"""Real BYO integration: bind **MCP tools** to a compiled, guarded routine.

This is the reference shape for the workflows Etchplan is built to compile, *structured tool calls with
data-flow-bindable arguments* (not free-text coding churn): look up a customer via one MCP tool, GUARD
eligibility, pass a mutation through a POLICY GATE (an auto-approve ceiling), then issue a credit via a second
MCP tool whose ``customer_id`` is **joined from the first tool's output**. Any guard failure, gate violation,
or unknown customer routes to your original agent; the live mutation carries an idempotency key.

    etch run examples/mcp/plan.json --input examples/mcp/input.json \
        --registry examples.mcp.mcp_tools:build_registry --fallback examples.mcp.mcp_tools:my_agent

The MCP wiring is one function, ``registry_from_mcp(session, tool_names)``, which maps each MCP tool name to
a registry callable. The example drives a ``FakeMcpSession`` so it runs with nothing installed; swap it for a
real ``mcp.ClientSession`` (see ``registry_from_mcp``'s docstring for the async bridge) and the same plan runs
against your live MCP server.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

from etchplan_core.ids import stable_id
from etchplan_core.schemas.plan import ExecutionPlan, PlanBudget, PlanMetadata, PlanNode, PlanSelector
from etchplan_core.schemas.policy import RuntimePolicy
from etchplan_runtime.registry import PolicyViolation, Registry

# --- MCP adapter -----------------------------------------------------------------------------------------

@dataclass
class CallToolResult:
    """The shape an MCP ``call_tool`` returns (subset): structured content + an error flag."""

    structuredContent: dict[str, Any] | None = None
    isError: bool = False


class McpSession(Protocol):
    """The one method the adapter needs, matches ``mcp.ClientSession.call_tool`` (minus async)."""

    def call_tool(self, name: str, arguments: dict[str, Any]) -> CallToolResult: ...


def registry_from_mcp(session: McpSession, tool_names: dict[str, str]) -> Registry:
    """Bind MCP tools to a Registry. ``tool_names`` maps the plan's tool name -> the MCP server's tool name.

    Each becomes a callable invoked with the node's resolved args as keyword arguments, returning the tool's
    structured content. For a REAL (async) ``mcp.ClientSession``, wrap the call to drive your event loop, e.g.::

        import anyio
        def call_tool(name, arguments):
            return anyio.from_thread.run(session.call_tool, name, arguments)

    and pass a shim exposing that sync ``call_tool``.
    """
    tools: dict[str, Callable[..., Any]] = {}
    for plan_name, server_name in tool_names.items():
        tools[plan_name] = _mcp_caller(session, server_name)
    return Registry(tools=tools, policies={"credit_ceiling": credit_ceiling_policy})


def _mcp_caller(session: McpSession, server_name: str) -> Callable[..., dict[str, Any]]:
    """Wrap one MCP tool as a keyword-args callable that returns its structured content."""

    def call(**arguments: Any) -> dict[str, Any]:
        result = session.call_tool(server_name, arguments)
        if result.isError:
            raise RuntimeError(f"mcp tool {server_name} failed: {result.structuredContent}")
        return result.structuredContent or {}

    return call


# --- the mutation gate (a registered policy: raises PolicyViolation to block) ----------------------------

def credit_ceiling_policy(payload: dict[str, Any]) -> None:
    """Auto-approve ceiling: a credit above the customer tier's limit must NOT be issued by the routine,     it routes to the agent (a human/escalation path) instead."""
    ceilings = {"gold": 50.0, "platinum": 200.0}
    ceiling = ceilings.get(payload.get("tier"), 0.0)
    if float(payload.get("amount_usd", 0)) > ceiling:
        raise PolicyViolation(f"credit {payload.get('amount_usd')} exceeds {payload.get('tier')} ceiling {ceiling}")


# --- a self-contained fake MCP server so the example runs with nothing installed -------------------------

_CUSTOMERS = {
    "emma@example.com": {"customer_id": "cus_emma", "tier": "gold", "eligible": True},
    "olivia@example.com": {"customer_id": "cus_olivia", "tier": "platinum", "eligible": True},
    "basic@example.com": {"customer_id": "cus_basic", "tier": "basic", "eligible": False},
}


class FakeMcpSession:
    """Stand-in MCP server: ``call_tool(name, arguments) -> CallToolResult``. Replace with a real session."""

    def __init__(self) -> None:
        self._issued: dict[str, dict[str, Any]] = {}  # idempotency_key -> credit (dedup live writes)

    def call_tool(self, name: str, arguments: dict[str, Any]) -> CallToolResult:
        if name == "crm.lookup_customer":
            row = _CUSTOMERS.get((arguments.get("email") or "").strip().lower())
            if row is None:
                return CallToolResult(structuredContent={"found": False, "customer_id": None, "tier": None, "eligible": False})
            return CallToolResult(structuredContent={"found": True, **row})
        if name == "billing.issue_credit":
            key = arguments.get("idempotency_key")
            if key in self._issued:  # idempotent replay returns the same credit
                return CallToolResult(structuredContent=self._issued[key])
            credit = {"credit_id": stable_id("cr", arguments), "status": "issued", "amount_usd": arguments.get("amount_usd")}
            if key is not None:
                self._issued[key] = credit
            return CallToolResult(structuredContent=credit)
        return CallToolResult(isError=True, structuredContent={"error": f"unknown tool {name}"})


def my_agent(inputs: Any = None, reason: str | None = None, **kwargs: Any) -> dict[str, Any]:
    """Your original agent, handles anything the routine declined (unknown/ineligible/over-ceiling)."""
    return {"handled_by": "original_agent", "reason": reason, "inputs": inputs}


def build_registry() -> Registry:
    """Bind the plan's tools to a (fake) MCP session + the mutation-gate policy."""
    return registry_from_mcp(
        FakeMcpSession(),
        tool_names={"crm.lookup_customer": "crm.lookup_customer", "billing.issue_credit": "billing.issue_credit"},
    )


def build_plan() -> ExecutionPlan:
    """Look up -> guard eligibility -> gate the amount -> issue a credit (customer_id joined from step 1)."""
    return ExecutionPlan(
        apiVersion="etchplan/v1alpha1",
        kind="ExecutionPlan",
        metadata=PlanMetadata(
            plan_id="plan_mcp_credit",
            plan_version_id=stable_id("planver", {"mcp": "credit"}),
            name="mcp_loyalty_credit",
            description="BYO MCP example: eligibility-guarded, policy-gated loyalty credit with idempotency.",
            source_patterns=[],
            created_at="2026-06-17T00:00:00+00:00",
        ),
        selector=PlanSelector(workflow="loyalty_credit", input_predicates=[], confidence_threshold=0.0),
        budget=PlanBudget(max_cost_usd=0.0, max_latency_ms=4000, max_tool_calls=4),
        inputs={"schema": {"type": "object", "required": ["email", "amount_usd"], "properties": {"email": {"type": "string"}, "amount_usd": {"type": "number"}}}},
        state_requirements={},
        nodes=[
            PlanNode(
                id="lookup",
                type="tool.call",
                tool="crm.lookup_customer",
                args={"email": "{{ inputs.email }}"},
                output={"var": "customer"},
                guards=[
                    {"assert": "customer.found == true", "reason": "unknown_customer", "on_fail": "fallback_original_agent"},
                    {"assert": "customer.eligible == true", "reason": "ineligible_tier", "on_fail": "fallback_original_agent"},
                ],
            ),
            PlanNode(
                id="credit_gate",
                type="policy.check",
                policy="credit_ceiling",
                input={"amount_usd": "{{ inputs.amount_usd }}", "tier": "{{ vars.customer.tier }}"},
                on_fail="fallback_original_agent",
            ),
            PlanNode(
                id="issue",
                type="tool.call",
                tool="billing.issue_credit",
                mode="live",
                args={
                    "customer_id": "{{ vars.customer.customer_id }}",  # <- data-flow join from step 1
                    "amount_usd": "{{ inputs.amount_usd }}",
                    "idempotency_key": "credit:{{ vars.customer.customer_id }}:{{ inputs.amount_usd }}",
                },
                output={"var": "credit"},
                guards=[{"assert": "credit.status == 'issued'", "reason": "credit_not_issued", "on_fail": "fallback_original_agent"}],
            ),
        ],
        outputs={
            "response": "Issued {{ vars.credit.amount_usd }} USD credit {{ vars.credit.credit_id }} to {{ vars.customer.customer_id }} ({{ vars.customer.tier }}).",
            "structured": {
                "customer_id": "{{ vars.customer.customer_id }}",
                "tier": "{{ vars.customer.tier }}",
                "credit_id": "{{ vars.credit.credit_id }}",
                "amount_usd": "{{ vars.credit.amount_usd }}",
            },
        },
        fallbacks={
            "fallback_original_agent": {"type": "agent.invoke", "agent": "my_agent", "reason": "{{ runtime.last_guard_failure }}"},
        },
        runtime_policies=RuntimePolicy(),
    )


if __name__ == "__main__":  # regenerate the committed artifacts
    import json
    from pathlib import Path

    here = Path(__file__).parent
    (here / "plan.json").write_text(json.dumps(build_plan().model_dump(mode="json"), indent=2, sort_keys=True), encoding="utf-8")
    (here / "input.json").write_text(json.dumps({"email": "emma@example.com", "amount_usd": 25}), encoding="utf-8")
    print(f"wrote {here / 'plan.json'} and {here / 'input.json'}")
