# SPDX-License-Identifier: Apache-2.0
"""Fetch REAL data for several structured agent workflows from public no-auth APIs.

Each domain runs a recurring multi-step workflow where a later step consumes a value an earlier step
returned (a real cross-step data flow). Output records share a uniform shape that ``build_corpus.py``
turns into Etchplan traces:

    {"entry": "<caller value>", "workflow_hint": "<domain>",
     "steps": [{"tool": "...", "namespace": "...", "input": {...}, "output": {...}}, ...]}

Stdlib only, so a cheap agent can run it directly against the live APIs.

Usage: python fetch_domain.py <domain> <out.jsonl> <entry> [<entry> ...]
       domains: ip_weather | zip_weather | github_repo | word_assoc | pokemon
"""

from __future__ import annotations

import json
import sys
import time
import urllib.parse
import urllib.request


def _get(url: str, headers: dict | None = None) -> object:
    """GET a URL and parse JSON (10s timeout). Sends a User-Agent (some APIs reject the default)."""
    base = {"User-Agent": "etchplan-example/1.0", "Accept": "application/json"}
    request = urllib.request.Request(url, headers={**base, **(headers or {})})
    with urllib.request.urlopen(request, timeout=10) as response:  # noqa: S310 (fixed https hosts)
        return json.loads(response.read().decode("utf-8"))


def _forecast(lat: object, lon: object) -> dict:
    """Open-meteo current forecast for a coordinate."""
    return _get(f"https://api.open-meteo.com/v1/forecast?latitude={lat}&longitude={lon}&current=temperature_2m,wind_speed_10m,relative_humidity_2m")


def fetch_ip_weather(ip: str) -> dict | None:
    """IP -> geolocation -> current weather at the located coordinates."""
    geo = _get(f"https://ipwho.is/{urllib.parse.quote(ip)}")
    if not geo.get("success"):
        return None
    lat, lon = geo["latitude"], geo["longitude"]
    forecast = _forecast(lat, lon)
    return {"entry": ip, "workflow_hint": "ip_weather", "steps": [
        {"tool": "geoip.locate", "namespace": "geoip", "input": {"ip": ip},
         "output": {"ip": geo["ip"], "latitude": lat, "longitude": lon, "country": geo.get("country"), "city": geo.get("city"), "country_code": geo.get("country_code")}},
        {"tool": "weather.forecast", "namespace": "weather", "input": {"latitude": lat, "longitude": lon}, "output": forecast},
    ]}


def fetch_zip_weather(zip_code: str) -> dict | None:
    """US ZIP -> postal place (lat/lon) -> current weather."""
    place = _get(f"https://api.zippopotam.us/us/{urllib.parse.quote(zip_code)}")
    spot = (place.get("places") or [None])[0]
    if not spot:
        return None
    lat, lon = spot["latitude"], spot["longitude"]
    forecast = _forecast(lat, lon)
    return {"entry": zip_code, "workflow_hint": "zip_weather", "steps": [
        {"tool": "postal.lookup", "namespace": "postal", "input": {"postal_code": zip_code},
         "output": {"post_code": place.get("post code"), "place_name": spot.get("place name"), "state": spot.get("state"), "latitude": lat, "longitude": lon}},
        {"tool": "weather.forecast", "namespace": "weather", "input": {"latitude": lat, "longitude": lon}, "output": forecast},
    ]}


def fetch_github_repo(slug: str) -> dict | None:
    """owner/repo -> repo metadata -> the repo's default-branch tip (branch flows from the repo)."""
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "etchplan-example"}
    repo = _get(f"https://api.github.com/repos/{slug}", headers)
    branch_name = repo["default_branch"]
    branch = _get(f"https://api.github.com/repos/{slug}/branches/{urllib.parse.quote(branch_name)}", headers)
    return {"entry": slug, "workflow_hint": "github_repo", "steps": [
        {"tool": "github.get_repo", "namespace": "github", "input": {"repo": slug},
         "output": {"full_name": repo["full_name"], "default_branch": branch_name, "stars": repo.get("stargazers_count"), "language": repo.get("language"), "owner_login": repo["owner"]["login"]}},
        {"tool": "github.get_branch", "namespace": "github", "input": {"repo": slug, "branch": branch_name},
         "output": {"name": branch["name"], "commit_sha": branch["commit"]["sha"], "protected": branch.get("protected")}},
    ]}


def fetch_word_assoc(word: str) -> dict | None:
    """word -> top semantic association -> associations of THAT word (the second query flows from the first)."""
    first = _get(f"https://api.datamuse.com/words?ml={urllib.parse.quote(word)}&max=5")
    if not first:
        return None
    related = first[0]["word"]
    second = _get(f"https://api.datamuse.com/words?ml={urllib.parse.quote(related)}&max=5")
    return {"entry": word, "workflow_hint": "word_assoc", "steps": [
        {"tool": "datamuse.related", "namespace": "datamuse", "input": {"word": word},
         "output": {"query": word, "top_related": related, "count": len(first)}},
        {"tool": "datamuse.related", "namespace": "datamuse", "input": {"word": related},
         "output": {"query": related, "top_related": (second[0]["word"] if second else None), "count": len(second)}},
    ]}


def fetch_pokemon(name: str) -> dict | None:
    """pokemon name -> its first ability's URL -> that ability's detail (URL flows between steps)."""
    poke = _get(f"https://pokeapi.co/api/v2/pokemon/{urllib.parse.quote(name)}")
    abilities = poke.get("abilities") or []
    if not abilities:
        return None
    ability_url = abilities[0]["ability"]["url"]
    ability = _get(ability_url)
    return {"entry": name, "workflow_hint": "pokemon", "steps": [
        {"tool": "pokeapi.get_pokemon", "namespace": "pokeapi", "input": {"name": name},
         "output": {"name": poke["name"], "height": poke.get("height"), "weight": poke.get("weight"), "base_experience": poke.get("base_experience"), "first_ability_url": ability_url}},
        {"tool": "pokeapi.get_ability", "namespace": "pokeapi", "input": {"url": ability_url},
         "output": {"name": ability["name"], "generation": (ability.get("generation") or {}).get("name"), "is_main_series": ability.get("is_main_series")}},
    ]}


DOMAINS = {
    "ip_weather": fetch_ip_weather,
    "zip_weather": fetch_zip_weather,
    "github_repo": fetch_github_repo,
    "word_assoc": fetch_word_assoc,
    "pokemon": fetch_pokemon,
}


def main(argv: list[str]) -> int:
    domain, out_path, entries = argv[1], argv[2], argv[3:]
    fetch = DOMAINS[domain]
    written = 0
    with open(out_path, "w", encoding="utf-8") as handle:
        for entry in entries:
            try:
                record = fetch(entry)
            except Exception as exc:  # a flaky entry should not abort the batch
                print(f"skip {entry}: {exc}", file=sys.stderr)
                continue
            if record is None:
                print(f"skip {entry}: no result", file=sys.stderr)
                continue
            handle.write(json.dumps(record) + "\n")
            written += 1
            time.sleep(0.25)  # be polite to free APIs
    print(f"wrote {written} {domain} records to {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
