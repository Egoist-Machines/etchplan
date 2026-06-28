# SPDX-License-Identifier: Apache-2.0
"""Hashing helpers used by schemas, storage, and benchmark fixtures."""

from __future__ import annotations

import hashlib
import json
from typing import Any


def sha256_json(payload: Any) -> str:
    """Return a stable sha256 digest for JSON-serializable payload content."""
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode()
    return f"sha256:{hashlib.sha256(encoded).hexdigest()}"
