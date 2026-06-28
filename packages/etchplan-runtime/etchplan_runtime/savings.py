# SPDX-License-Identifier: Apache-2.0
"""Per-serve savings computation, the honest money/time math behind `etch report`.

A compiled routine saves money and time only against a *baseline*: what the
original agent would have cost/taken for the same workflow. We never measure
that baseline live on a realized serve (the whole point is that the agent did
NOT run), so the dollar figure is only ever as trustworthy as its baseline
anchor. This module is deliberate about that, every figure carries a ``basis``
(how it was derived) and a ``provenance`` (the honesty label for the money
number), and it refuses to invent a dollar saving it cannot support.

Basis taxonomy (after the measurement-honesty policy in the README):

- ``shadow_measured``, the routine AND the agent both ran (shadow mode), so the
  wall-time delta is a real measured A/B. No money is *realized* (the agent's
  answer was served), so ``cost_saved_usd`` is 0 here, shadow rows are evidence
  of *potential*, surfaced separately by the report.
- ``recorded_baseline``, a realized routine serve, compared against the mined
  pattern's recorded average cost/latency (provenance "recorded").
- ``estimated_baseline``- a realized serve against a hand-set/estimated baseline.
- ``api_token_priced``, the routine itself called an LLM and we priced its token
  usage from a supplied price table (the compiled side is measured).
- ``no_baseline``, a realized serve with no baseline anchor: 0 dollars
  claimed, provenance "unknown". Honest silence beats a made-up number.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from etchplan_core.schemas.plan import ExecutionPlan

SHADOW_MEASURED = "shadow_measured"
RECORDED_BASELINE = "recorded_baseline"
ESTIMATED_BASELINE = "estimated_baseline"
API_TOKEN_PRICED = "api_token_priced"
NO_BASELINE = "no_baseline"
ADVISORY_POTENTIAL = "advisory_potential"

# Strongest → weakest. The money figure's provenance is the WEAKER of the
# baseline and compiled sides, so a recorded baseline + a measured (≈$0)
# compiled cost yields "recorded", never "measured", a realized serve can
# never claim "measured" money because the agent counterfactual was not run.
_PROVENANCE_RANK = {"measured": 4, "recorded": 3, "estimated": 2, "assumed": 1, "unknown": 0}


def _weaker(a: str, b: str) -> str:
    """Return the less-trustworthy of two provenance labels."""
    return a if _PROVENANCE_RANK.get(a, 0) <= _PROVENANCE_RANK.get(b, 0) else b


@dataclass
class Saving:
    """One serve's measured/recorded savings, ready to persist in ``run_savings``."""

    plan_id: str
    served: str  # "routine" (realized) | "shadow" (measured, not realized)
    baseline_cost_usd: float | None
    compiled_cost_usd: float
    cost_saved_usd: float
    baseline_wall_ms: float | None
    compiled_wall_ms: float
    wall_ms_saved: float
    basis: str
    provenance: str
    harness: str | None = None
    session_id: str | None = None


def price_usage(usage: dict[str, Any] | None, price_table: dict[str, float] | None) -> float | None:
    """Price accumulated token usage in USD, or None when it cannot be priced honestly.

    ``price_table`` is USD per 1M tokens, keyed ``input``/``output``/``cached``.
    We intentionally ship NO default prices, an un-supplied table returns None
    (unknown) rather than a guessed dollar amount.
    """
    if not usage or not price_table:
        return None
    per_million = lambda key: float(price_table.get(key, 0.0)) / 1_000_000.0  # noqa: E731
    prompt = int(usage.get("prompt_tokens", 0) or 0)
    cached = int(usage.get("cached_tokens", 0) or 0)
    completion = int(usage.get("completion_tokens", 0) or 0)
    uncached_prompt = max(prompt - cached, 0)
    return round(
        uncached_prompt * per_million("input")
        + cached * per_million("cached")
        + completion * per_million("output"),
        6,
    )


def compute_saving(
    plan: ExecutionPlan,
    stats: dict[str, Any],
    *,
    served: str,
    agent_wall_ms: float | None = None,
    model_backend: Any | None = None,
    price_table: dict[str, float] | None = None,
    harness: str | None = None,
    session_id: str | None = None,
) -> Saving:
    """Compute a single serve's savings from the plan's baseline anchor and runtime stats.

    ``served`` is "routine" for a realized serve or "shadow" for a shadow comparison
    (where ``agent_wall_ms`` is the measured agent wall time). The compiled cost is
    measured: a deterministic routine (no model nodes) costs $0; a routine that
    called an LLM is priced from ``model_backend.usage`` when a ``price_table`` is
    given, else left unpriced (provenance "unknown").
    """
    meta = plan.metadata
    compiled_wall_ms = round(float(stats.get("wall_ms", 0.0) or 0.0), 3)
    model_calls = int(stats.get("model_node_calls", 0) or 0)

    # Compiled (routine) cost, measured by construction.
    if model_calls == 0:
        compiled_cost, compiled_provenance = 0.0, "measured"
    else:
        priced = price_usage(getattr(model_backend, "usage", None), price_table)
        if priced is None:
            compiled_cost, compiled_provenance = 0.0, "unknown"  # routine used an LLM we can't price
        else:
            compiled_cost, compiled_provenance = priced, "measured"

    baseline_cost = meta.baseline_cost_usd
    baseline_lat = meta.baseline_latency_ms
    baseline_prov = meta.baseline_provenance or "unknown"

    if served == "advisory":
        # The routine matched an APPROVED trigger but did not serve, the harness ran the
        # tool anyway and we only injected a hint. Record the POTENTIAL only: zero realized
        # money/time, but the baseline anchor is kept so the report can show "potential if
        # enforced". Provenance follows the baseline (never upgraded to measured).
        return Saving(
            plan_id=meta.plan_id,
            served="advisory",
            baseline_cost_usd=baseline_cost,
            compiled_cost_usd=compiled_cost,
            cost_saved_usd=0.0,
            baseline_wall_ms=baseline_lat,
            compiled_wall_ms=compiled_wall_ms,
            wall_ms_saved=0.0,
            basis=ADVISORY_POTENTIAL,
            provenance=(baseline_prov if baseline_cost is not None else "unknown"),
            harness=harness,
            session_id=session_id,
        )

    if served == "shadow":
        # Real measured A/B latency; money is NOT realized (the agent served).
        measured_agent_wall = agent_wall_ms if agent_wall_ms is not None else baseline_lat
        wall_saved = round((measured_agent_wall - compiled_wall_ms), 3) if measured_agent_wall is not None else 0.0
        return Saving(
            plan_id=meta.plan_id,
            served="shadow",
            baseline_cost_usd=baseline_cost,
            compiled_cost_usd=compiled_cost,
            cost_saved_usd=0.0,  # evidence of potential, not realized savings
            baseline_wall_ms=measured_agent_wall,
            compiled_wall_ms=compiled_wall_ms,
            wall_ms_saved=wall_saved,
            basis=SHADOW_MEASURED,
            provenance="measured",  # the TIME delta is measured; cost_saved is an honest 0
            harness=harness,
            session_id=session_id,
        )

    # Realized routine serve.
    if baseline_cost is None and baseline_lat is None:
        return Saving(
            plan_id=meta.plan_id,
            served="routine",
            baseline_cost_usd=None,
            compiled_cost_usd=compiled_cost,
            cost_saved_usd=0.0,
            baseline_wall_ms=None,
            compiled_wall_ms=compiled_wall_ms,
            wall_ms_saved=0.0,
            basis=NO_BASELINE,
            provenance="unknown",
            harness=harness,
            session_id=session_id,
        )

    cost_saved = round((baseline_cost - compiled_cost), 6) if baseline_cost is not None else 0.0
    wall_saved = round((baseline_lat - compiled_wall_ms), 3) if baseline_lat is not None else 0.0
    if model_calls > 0 and compiled_provenance == "measured":
        basis = API_TOKEN_PRICED
    elif baseline_prov == "recorded":
        basis = RECORDED_BASELINE
    else:
        basis = ESTIMATED_BASELINE
    # Money is only as trustworthy as the weaker of the two sides.
    money_provenance = _weaker(baseline_prov, compiled_provenance) if baseline_cost is not None else "unknown"
    return Saving(
        plan_id=meta.plan_id,
        served="routine",
        baseline_cost_usd=baseline_cost,
        compiled_cost_usd=compiled_cost,
        cost_saved_usd=cost_saved,
        baseline_wall_ms=baseline_lat,
        compiled_wall_ms=compiled_wall_ms,
        wall_ms_saved=wall_saved,
        basis=basis,
        provenance=money_provenance,
        harness=harness,
        session_id=session_id,
    )
