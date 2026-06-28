# SPDX-License-Identifier: Apache-2.0
"""Turn the real open-meteo records (from fetch.py) into normalized Etchplan traces.

Each city becomes one trace of a recurring 3-step structured workflow:

    user_message("<city>")
    weather.geocode(name)        -> {latitude, longitude, country_code, timezone, ...}
    weather.forecast(lat, lon)   -> current temperature / wind / humidity
    weather.air_quality(lat, lon)-> current pm10 / pm2_5

The tool inputs/outputs are the REAL request args and live API responses; forecast/air_quality are
called with the lat/lon that geocode returned, so the miner can recover the cross-step data flow.
Outputs go through the normal capture → compact → redact → slot path (structured capture is the default).

Usage: python build.py <records_glob_dir> <out_traces.jsonl>
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from etchplan_ingest.hook_common import build_raw_trace, build_tool_step


def _ts(trace_index: int, step: int) -> str:
    """Deterministic ISO timestamp per (trace, step), fixed base so the corpus is reproducible."""
    return f"2026-06-23T{trace_index % 24:02d}:{step:02d}:00+00:00"


def build_trace(record: dict, trace_index: int) -> dict:
    """Build one raw trace (user message + 3 real tool calls) from a fetched record."""
    city = record["city"]
    user_event = {
        "kind": "user_message",
        "name": "user_request",
        "timestamp": _ts(trace_index, 0),
        "input": {"content": city},
        "output": {},
    }
    steps = [user_event]
    for i, (tool, key) in enumerate([("weather.geocode", "geocode"), ("weather.forecast", "forecast"), ("weather.air_quality", "air_quality")], start=1):
        steps.append(build_tool_step(
            name=tool,
            namespace="weather",
            tool_input=record[f"{key}_input"],
            response=record[f"{key}_output"],
            timestamp=_ts(trace_index, i),
            index=i,
            mutability="read_only",
            capture_output_shape=True,
        ))
    return build_raw_trace(
        trace_id=f"wx_{trace_index:03d}",
        app_id="weather_agent",
        workflow_hint="weather_brief",
        session_id=f"wx_session_{trace_index:03d}",
        timestamps=[_ts(trace_index, s) for s in range(4)],
        session_ended=True,
        steps=steps,
        extra_metadata={"source_api": "open-meteo", "city": city},
    )


def main(argv: list[str]) -> int:
    records_dir, out_path = Path(argv[1]), Path(argv[2])
    records = []
    for batch in sorted(records_dir.glob("batch_*.jsonl")):
        for line in batch.read_text(encoding="utf-8").splitlines():
            if line.strip():
                records.append(json.loads(line))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    written = 0
    with out_path.open("w", encoding="utf-8") as handle:
        for index, record in enumerate(records):
            # Write RAW traces; `etch import jsonl` (read_jsonl) normalizes/redacts/slots once on import.
            handle.write(json.dumps(build_trace(record, index)) + "\n")
            written += 1
    print(f"built {written} raw traces -> {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
