# SPDX-License-Identifier: Apache-2.0
"""Fetch REAL data for the weather-brief workflow from the open-meteo public APIs (no key, no auth).

For each city this runs the actual 3-step workflow and records the live responses:
  1. geocode(name)            -> {latitude, longitude, country_code, timezone, ...}
  2. forecast(lat, lon)       -> current temperature / wind / humidity
  3. air_quality(lat, lon)    -> current pm10 / pm2_5

It writes one JSON record per city (the real request args + real responses) to an output JSONL.
Stdlib only so a cheap agent can run it directly. `build.py` turns these records into Etchplan traces.

Usage: python fetch.py <out.jsonl> "City One" "City Two" ...
"""

from __future__ import annotations

import json
import sys
import time
import urllib.parse
import urllib.request

GEOCODE = "https://geocoding-api.open-meteo.com/v1/search?name={name}&count=1&language=en&format=json"
FORECAST = "https://api.open-meteo.com/v1/forecast?latitude={lat}&longitude={lon}&current=temperature_2m,wind_speed_10m,relative_humidity_2m"
AIR = "https://air-quality-api.open-meteo.com/v1/air-quality?latitude={lat}&longitude={lon}&current=pm10,pm2_5"


def _get(url: str) -> dict:
    """GET a URL and parse JSON (8s timeout); raise on transport/parse error."""
    with urllib.request.urlopen(url, timeout=8) as response:  # noqa: S310 (fixed https hosts)
        return json.loads(response.read().decode("utf-8"))


def fetch_city(city: str) -> dict | None:
    """Run the 3-step workflow for one city; return the real args+responses, or None if not geocoded."""
    geo = _get(GEOCODE.format(name=urllib.parse.quote(city)))
    results = geo.get("results") or []
    if not results:
        return None
    place = results[0]
    lat, lon = place["latitude"], place["longitude"]
    forecast = _get(FORECAST.format(lat=lat, lon=lon))
    air = _get(AIR.format(lat=lat, lon=lon))
    return {
        "city": city,
        "geocode_input": {"name": city},
        "geocode_output": place,
        "forecast_input": {"latitude": lat, "longitude": lon},
        "forecast_output": forecast,
        "air_quality_input": {"latitude": lat, "longitude": lon},
        "air_quality_output": air,
    }


def main(argv: list[str]) -> int:
    out_path, cities = argv[1], argv[2:]
    written = 0
    with open(out_path, "w", encoding="utf-8") as handle:
        for city in cities:
            try:
                record = fetch_city(city)
            except Exception as exc:  # a flaky city should not abort the batch
                print(f"skip {city}: {exc}", file=sys.stderr)
                continue
            if record is None:
                print(f"skip {city}: no geocode result", file=sys.stderr)
                continue
            handle.write(json.dumps(record) + "\n")
            written += 1
            time.sleep(0.2)  # be polite to the free API
    print(f"wrote {written} records to {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
