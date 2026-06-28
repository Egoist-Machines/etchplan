# SPDX-License-Identifier: Apache-2.0
"""Stable identifier helpers for deterministic fixtures and compiled artifacts."""

from __future__ import annotations

import hashlib
import json
from typing import Any


def stable_id(prefix: str, payload: Any, length: int = 16) -> str:
    """Return a deterministic identifier from JSON-serializable payload content."""
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode()
    digest = hashlib.sha256(encoded).hexdigest()[:length]
    return f"{prefix}_{digest}"
