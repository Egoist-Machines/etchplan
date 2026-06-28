# SPDX-License-Identifier: Apache-2.0
"""Deterministic slotting of customer, order, refund, and benchmark identifiers."""

from __future__ import annotations

import re
from typing import Any

SLOT_PATTERNS = {
    # Demo / benchmark identifier prefixes.
    "customer_id": re.compile(r"\bcust_[A-Za-z0-9_-]+\b"),
    "order_id": re.compile(r"\bord_[A-Za-z0-9_-]+\b"),
    "refund_id": re.compile(r"\brf_[A-Za-z0-9_-]+\b"),
    "task_id": re.compile(r"\b(task|wa|app|tau)_[A-Za-z0-9_-]+\b"),
    # Generic real-world identifiers (high precision, to avoid slotting ordinary words). Slotting a
    # caller-supplied identifier is what lets a real workflow's ENTRY argument bind (as an ambient /
    # extracted parameter) instead of refusing as an unbindable free-text value.
    "uuid": re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"),
    "ip_address": re.compile(r"\b(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)\b"),
}


class Slotter:
    """Maps concrete identifiers to stable slot tokens within one import run."""

    def __init__(self) -> None:
        """Initialize an empty concrete-value to slot-token mapping."""
        self.slot_values: dict[str, str] = {}

    def slot_payload(self, payload: Any) -> tuple[Any, dict[str, str]]:
        """Slot identifiers in a payload and return the payload plus observed slots."""
        before = dict(self.slot_values)
        slotted = self._slot_value(payload)
        observed = {value: slot for value, slot in self.slot_values.items() if before.get(value) != slot}
        return slotted, observed

    def _slot_value(self, value: Any) -> Any:
        """Recursively slot identifiers in supported JSON values."""
        if isinstance(value, dict):
            return {key: self._slot_value(nested) for key, nested in value.items()}
        if isinstance(value, list):
            return [self._slot_value(item) for item in value]
        if isinstance(value, str):
            return self._slot_string(value)
        return value

    def _slot_string(self, value: str) -> str:
        """Replace matching concrete identifiers in a string with slot tokens."""
        slotted = value
        for slot_name, pattern in SLOT_PATTERNS.items():
            slotted = pattern.sub(lambda match, slot_name=slot_name: self._token_for(slot_name, match.group(0)), slotted)
        return slotted

    def _token_for(self, slot_name: str, concrete: str) -> str:
        """Return the existing or newly assigned slot token for a concrete value."""
        if concrete not in self.slot_values:
            self.slot_values[concrete] = f"{{{{{slot_name}_{len(self.slot_values) + 1}}}}}"
        return self.slot_values[concrete]
