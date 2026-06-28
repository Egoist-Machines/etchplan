# SPDX-License-Identifier: Apache-2.0
"""Turn uniform domain records (from fetch_domain.py) into normalized-ready Etchplan traces.

Each record becomes one trace: a user_message carrying the caller's entry value, followed by the
domain's tool calls with their real inputs/outputs. Writes RAW traces, `etch import jsonl` normalizes,
redacts, and slots them once on import.

Usage: python build_corpus.py <records.jsonl> <out_traces.jsonl>
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from etchplan_ingest.hook_common import build_raw_trace, build_tool_step


def _ts(trace_index: int, step: int) -> str:
    """Deterministic ISO timestamp per (trace, step) so a rebuilt corpus is reproducible."""
    return f"2026-06-23T{trace_index % 24:02d}:{step:02d}:00+00:00"


def build_trace(record: dict, trace_index: int) -> dict:
    """Build one raw trace (user message + the domain's real tool calls) from a record."""
    steps = [{
        "kind": "user_message",
        "name": "user_request",
        "timestamp": _ts(trace_index, 0),
        "input": {"content": str(record["entry"])},
        "output": {},
    }]
    for i, step in enumerate(record["steps"], start=1):
        steps.append(build_tool_step(
            name=step["tool"],
            namespace=step["namespace"],
            tool_input=step["input"],
            response=step["output"],
            timestamp=_ts(trace_index, i),
            index=i,
            mutability="read_only",
            capture_output_shape=True,
        ))
    hint = record["workflow_hint"]
    return build_raw_trace(
        trace_id=f"{hint}_{trace_index:03d}",
        app_id="real_api_agent",
        workflow_hint=hint,
        session_id=f"{hint}_session_{trace_index:03d}",
        timestamps=[_ts(trace_index, s) for s in range(len(steps))],
        session_ended=True,
        steps=steps,
        extra_metadata={"entry": str(record["entry"])},
    )


def main(argv: list[str]) -> int:
    records_path, out_path = Path(argv[1]), Path(argv[2])
    out_path.parent.mkdir(parents=True, exist_ok=True)
    written = 0
    with out_path.open("w", encoding="utf-8") as handle:
        for index, line in enumerate(records_path.read_text(encoding="utf-8").splitlines()):
            if line.strip():
                handle.write(json.dumps(build_trace(json.loads(line), index)) + "\n")
                written += 1
    print(f"built {written} raw traces -> {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
