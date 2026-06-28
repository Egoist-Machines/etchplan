# SPDX-License-Identifier: Apache-2.0
"""Quarantined v0 estimator: fixed per-trace assumptions, NOT measurements.

These constants were the original MVP's stand-in for compiled-side metrics.
They are kept only so report pipelines that cannot execute a plan can still
produce a clearly labeled rough estimate. Every metric derived from them is
tagged provenance="assumed" and the enclosing ValidationRun is tagged
measurement_mode="estimator_v0_assumed". Never present these numbers as
findings; use etchplan_validator.executed_replay for measured validation.
"""

from __future__ import annotations

from dataclasses import dataclass

from etchplan_core.schemas.trace import Trace


@dataclass(frozen=True)
class EstimatorAssumptionsV0:
    """Fixed per-compiled-trace assumptions used by the v0 estimator."""

    cost_usd_per_trace: float = 0.006
    latency_ms_per_trace: int = 650
    tool_calls_per_trace: int = 5
    llm_calls_per_trace: int = 1


def estimate_compiled_metrics(
    traces: list[Trace],
    fallback_count: int,
    assumptions: EstimatorAssumptionsV0 | None = None,
) -> dict[str, float]:
    """Estimate compiled-side totals from fixed assumptions plus recorded fallback costs.

    Fallback traces are assumed to cost what the recorded baseline cost; the
    attribution takes the first ``fallback_count`` traces, which is itself an
    approximation, not an identification of the actual fallback cases.
    """
    assumptions = assumptions or EstimatorAssumptionsV0()
    compiled_count = max(len(traces) - fallback_count, 0)
    head = traces[:fallback_count]
    return {
        "cost_usd": sum(trace.cost.usd for trace in head) + compiled_count * assumptions.cost_usd_per_trace,
        "latency_ms": sum(trace.cost.latency_ms for trace in head) + compiled_count * assumptions.latency_ms_per_trace,
        "tool_calls": sum(trace.cost.tool_calls for trace in head) + compiled_count * assumptions.tool_calls_per_trace,
        "llm_calls": sum(trace.cost.llm_calls for trace in head) + compiled_count * assumptions.llm_calls_per_trace,
        "compiled_count": float(compiled_count),
    }
