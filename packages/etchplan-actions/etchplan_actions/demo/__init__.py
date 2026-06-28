# SPDX-License-Identifier: Apache-2.0
"""Bundled toy-refund fixtures for ``etch demo`` (the same data as examples/toy_refund_agent).

Shipped inside the package (not under examples/) so ``etch demo`` works from an installed wheel,
not only from a source checkout.
"""

from __future__ import annotations

import json
from importlib import resources
from typing import Any

_PKG = "etchplan_actions.demo"


def demo_traces() -> list[dict[str, Any]]:
    """Return the 20 toy refund raw-trace records (same shape `etch import jsonl` consumes)."""
    text = (resources.files(_PKG) / "refund_traces.jsonl").read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def demo_input() -> dict[str, Any]:
    """Return the eligible-refund input payload for the final `etch run` step of the demo."""
    return json.loads((resources.files(_PKG) / "refund_input.json").read_text(encoding="utf-8"))
