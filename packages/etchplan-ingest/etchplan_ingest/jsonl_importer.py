# SPDX-License-Identifier: Apache-2.0
"""JSONL importer for historical traces and local benchmark fixtures."""

from __future__ import annotations

import json
from pathlib import Path

from etchplan_core.schemas.trace import Trace

from etchplan_ingest.normalizer import normalize_trace


def read_jsonl(path: Path, source: str = "jsonl") -> list[Trace]:
    """Read newline-delimited JSON traces and normalize each record."""
    traces: list[Trace] = []
    with path.open("r", encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, start=1):
            stripped = line.strip()
            if not stripped:
                continue
            try:
                traces.append(normalize_trace(json.loads(stripped), source=source))
            except json.JSONDecodeError as exc:
                raise ValueError(f"invalid JSONL at {path}:{line_number}") from exc
    return traces
