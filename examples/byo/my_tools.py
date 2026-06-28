"""Bring-your-own-agent example for ``etch run``, bind YOUR tools to a compiled ExecutionPlan.

A toy "weather lookup" workflow that needs NO benchmark and NO external services: look up a city's weather
via a custom tool, GUARD that it was found (an unknown city routes to your fallback agent instead of
guessing), convert to Fahrenheit with a deterministic function, and return. This is the template for
pointing the deterministic, guarded, audited runtime at your OWN agent's tools:

    etch run examples/byo/plan.json --input examples/byo/input.json \
        --registry examples.byo.my_tools:build_registry --fallback examples.byo.my_tools:my_agent

Swap ``weather.current`` / ``to_fahrenheit`` for your real tools (API clients, MCP tool wrappers, ...).
Every mutating tool you register can carry a ``policy.check`` gate; any guard failure or node error routes
to ``--fallback`` (your original agent) and is recorded in the audit trail.
"""

from __future__ import annotations

from typing import Any

from etchplan_core.ids import stable_id
from etchplan_core.schemas.plan import ExecutionPlan, PlanBudget, PlanMetadata, PlanNode, PlanSelector
from etchplan_core.schemas.policy import RuntimePolicy
from etchplan_runtime.registry import Registry

# A stand-in "tool backend", replace with your real API/MCP calls.
_WEATHER = {
    "london": {"temp_c": 12, "condition": "cloudy"},
    "cairo": {"temp_c": 34, "condition": "sunny"},
    "oslo": {"temp_c": -3, "condition": "snow"},
}


def weather_current(city: str) -> dict[str, Any]:
    """Tool: return a city's current weather (None temp for an unknown city -> the guard will fall back)."""
    return _WEATHER.get((city or "").strip().lower(), {"temp_c": None, "condition": None})


def to_fahrenheit(celsius: float) -> dict[str, Any]:
    """Deterministic function: Celsius -> Fahrenheit (no LLM, no side effects)."""
    return {"value": round(celsius * 9 / 5 + 32, 1)}


def my_agent(inputs: Any = None, reason: str | None = None, **kwargs: Any) -> dict[str, Any]:
    """Stand-in for YOUR original agent, the runtime invokes this as ``fallback_agent(inputs, reason=...)``
    when a guard fails or a node errors, and (in ``--shadow`` mode) on every call to compare against the
    routine. A real agent would solve the task with an LLM; this one returns the same ``structured`` shape
    the routine produces so shadow mode can check agreement out of the box."""
    city = (inputs or {}).get("city", "") if isinstance(inputs, dict) else ""
    w = weather_current(city)
    structured = {
        "city": city,
        "condition": w["condition"],
        "fahrenheit": to_fahrenheit(w["temp_c"])["value"] if w["temp_c"] is not None else None,
    }
    return {"handled_by": "original_agent", "reason": reason, "structured": structured}


def build_registry() -> Registry:
    """Bind tool/function names (as the plan references them) to your callables. This is what
    ``etch run --registry examples.byo.my_tools:build_registry`` loads."""
    return Registry(
        tools={"weather.current": weather_current},
        functions={"to_fahrenheit": to_fahrenheit},
    )


def build_plan() -> ExecutionPlan:
    """The compiled routine. In production this is produced by `etch compile pattern` from a mined
    workflow; here it is hand-written so the example is self-contained."""
    return ExecutionPlan(
        apiVersion="etchplan/v1alpha1",
        kind="ExecutionPlan",
        metadata=PlanMetadata(
            plan_id="plan_byo_weather",
            plan_version_id=stable_id("planver", {"byo": "weather"}),
            name="byo_weather_demo",
            description="Bring-your-own-tools example: weather lookup with a guard + fallback.",
            source_patterns=[],
            created_at="2026-06-17T00:00:00+00:00",
            # Baseline counterfactual for the savings ledger. Hand-set here (this demo
            # has no mined traces), so provenance is "estimated", a compiled-from-mining
            # plan gets these "recorded" from the pattern's measured averages. This is
            # what lets `etch report` show real (honestly-labeled) money/time saved.
            baseline_cost_usd=0.012,
            baseline_latency_ms=1800.0,
            baseline_provenance="estimated",
        ),
        selector=PlanSelector(workflow="weather_lookup", input_predicates=[], confidence_threshold=0.0),
        budget=PlanBudget(max_cost_usd=0.0, max_latency_ms=2000, max_tool_calls=3),
        inputs={"schema": {"type": "object", "required": ["city"], "properties": {"city": {"type": "string"}}}},
        state_requirements={},
        nodes=[
            PlanNode(
                id="lookup",
                type="tool.call",
                tool="weather.current",
                args={"city": "{{ inputs.city }}"},
                output={"var": "weather"},
                guards=[{"assert": "weather.temp_c != null", "reason": "unknown_city", "on_fail": "fallback_original_agent"}],
            ),
            PlanNode(
                id="convert",
                type="deterministic.function",
                function="to_fahrenheit",
                args={"celsius": "{{ vars.weather.temp_c }}"},
                output={"var": "fahrenheit"},
            ),
        ],
        outputs={
            "response": "Weather in {{ inputs.city }}: {{ vars.weather.condition }}, {{ vars.fahrenheit.value }}F",
            "structured": {
                "city": "{{ inputs.city }}",
                "fahrenheit": "{{ vars.fahrenheit.value }}",
                "condition": "{{ vars.weather.condition }}",
            },
        },
        fallbacks={
            "fallback_original_agent": {"type": "agent.invoke", "agent": "my_agent", "reason": "{{ runtime.last_guard_failure }}"},
        },
        runtime_policies=RuntimePolicy(),
    )
