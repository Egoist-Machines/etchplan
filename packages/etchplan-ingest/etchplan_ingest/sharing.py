# SPDX-License-Identifier: Apache-2.0
"""Redact-before-share: turn a captured trace/plan/hook-events file into a copy safe to share.

Etchplan is local-first, captured agent traces (``~/.etchplan/hook_events.jsonl``) and
compiled plans can contain secrets, PII, and concrete identifiers. Before any of that
leaves the machine (sharing a repro, opening an issue, or, later, uploading to a hosted
service) it must be redacted. This reuses the exact ingest-time primitives so "shared"
data matches what the pipeline already normalizes: secret/PII-key + email/phone redaction
(``redact_payload``) plus deterministic identifier slotting (``Slotter``).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from etchplan_ingest.redaction import redact_payload, redact_value
from etchplan_ingest.slotter import Slotter


def redact_for_share(payload: Any, slotter: Slotter | None = None) -> Any:
    """Return a redacted + slotted copy of one JSON value (dict, list, or scalar).

    Pass a shared ``slotter`` across records to keep slot tokens stable within a file.
    """
    slotter = slotter or Slotter()
    redacted = redact_payload(payload) if isinstance(payload, dict) else redact_value(payload)
    slotted, _ = slotter.slot_payload(redacted)
    return slotted


def redact_file(in_path: Path, out_path: Path, jsonl: bool | None = None) -> dict[str, Any]:
    """Redact a ``.json`` (single object/array) or ``.jsonl`` (one object per line) file.

    A single ``Slotter`` is shared across all records so identical identifiers map to the
    same token throughout the output. Returns stats ``{records, slots, format, out}``. The
    output never contains the original secrets/PII/identifiers.
    """
    raw = in_path.read_text(encoding="utf-8")
    if jsonl is None:
        jsonl = in_path.suffix == ".jsonl"
    slotter = Slotter()
    records = 0
    if jsonl:
        lines = []
        for line in raw.splitlines():
            if not line.strip():
                continue
            lines.append(json.dumps(redact_for_share(json.loads(line), slotter), sort_keys=True))
            records += 1
        out_path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    else:
        doc = json.loads(raw)
        records = len(doc) if isinstance(doc, list) else 1
        out_path.write_text(json.dumps(redact_for_share(doc, slotter), indent=2, sort_keys=True), encoding="utf-8")
    return {"records": records, "slots": len(slotter.slot_values), "format": "jsonl" if jsonl else "json", "out": str(out_path)}
