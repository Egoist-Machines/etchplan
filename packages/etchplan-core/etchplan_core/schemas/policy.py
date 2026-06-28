# SPDX-License-Identifier: Apache-2.0
"""Runtime policy schemas used by compiled plans and sandbox execution."""

from __future__ import annotations

from etchplan_core.schemas.common import EtchplanModel


class RuntimePolicy(EtchplanModel):
    """Controls fallback, write safety, and budget enforcement for a plan run."""

    write_mode: str = "guarded"
    require_idempotency_for_mutations: bool = True
    max_fallback_rate: float = 0.15
    canary_percentage: int = 5
    allow_live_writes: bool = True
