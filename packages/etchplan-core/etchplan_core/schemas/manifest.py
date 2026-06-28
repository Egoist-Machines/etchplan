# SPDX-License-Identifier: Apache-2.0
"""Author-declared tool invariant manifests for compositional plan verification.

Inspired by the invariant-enforcing tool protocol in "Agent JIT Compilation
for Latency-Optimizing Web Agent Planning and Scheduling" (arXiv:2605.21470):
each tool or deterministic function declares the abstract state facts it
requires (preconditions) and guarantees (postconditions), so a plan's node
sequence can be statically checked for state-flow correctness. Declared
invariants complement the guards mining learns from traces: declare where an
author can, learn where they cannot.
"""

from __future__ import annotations

from pydantic import Field

from etchplan_core.schemas.common import EtchplanModel


class ToolInvariantManifest(EtchplanModel):
    """Pre/postcondition facts for one tool or deterministic function name."""

    name: str
    preconditions: list[str] = Field(default_factory=list)
    postconditions: list[str] = Field(default_factory=list)
