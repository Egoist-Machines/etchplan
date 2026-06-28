# Real trace corpora (live public APIs)

Structured agent-style traces over real, no-auth public APIs, for exercising the
mine → compile → run pipeline on _etchplan_'s sweet spot, structured tool workflows, without the heavy
benchmark harness. Unlike the synthetic [`toy_refund_agent`](../toy_refund_agent/), the tool
inputs/outputs are live API data; unlike a coding capture, the steps are structured and
data-flow-connected. The data was gathered by several cheap agents calling the APIs in parallel.

Each domain is a recurring multi-step workflow: a caller-supplied entry parameter, then steps whose
arguments flow from a prior step's real output.

| domain | workflow | API(s) | entry |
|---|---|---|---|
| [`weather_brief`](weather_brief/) | geocode(city) → forecast → air_quality | open-meteo | city name |
| [`ip_weather`](ip_weather/) | geoip(ip) → forecast | ipwho.is + open-meteo | IP address |
| [`zip_weather`](zip_weather/) | postal(zip) → forecast | zippopotam + open-meteo | US ZIP |
| [`github_repo`](github_repo/) | get_repo(slug) → get_branch | api.github.com | owner/repo |
| [`word_assoc`](word_assoc/) | related(word) → related(top) | datamuse | word |
| [`pokemon`](pokemon/) | get_pokemon(name) → get_ability(url) | pokeapi | name |

## All six compile to zero-model-call routines

```bash
db=/tmp/real.sqlite; rm -f "$db"
for d in weather_brief ip_weather zip_weather github_repo word_assoc pokemon; do
  uv run etch import jsonl examples/real_traces/$d/traces.jsonl --db $db
done
uv run etch yield --db $db --min-support 3      # -> compiled 6/6, 0 unbindable_arguments
```

In each, the entry becomes a caller parameter and the downstream arguments flow from a prior step's output
(e.g. `forecast.lat/lon` ← `geocode`; `get_branch.branch` ← `get_repo.default_branch`), value-varying across
instances. This works because the binder treats a single-token caller value as an `ambient` parameter
(not an `unbindable_arguments` refusal) and the slotter recognizes generic identifiers (IPs, UUIDs).
Multi-token free text (shell commands, code edits) still correctly refuses, see
[docs/results.md](../../docs/results.md).

## Regenerate

The committed `traces.jsonl` files are fixed snapshots (live values differ each run; the *structure*, one recurring template per domain with varying flows, does not). To refresh a domain:

```bash
# 1. fetch live data (stdlib only; a cheap agent can run this directly)
uv run python examples/real_traces/fetch_domain.py <domain> /tmp/recs.jsonl <entry> <entry> ...
# 2. build raw _etchplan_ traces (etch import jsonl normalizes/redacts/slots on import)
uv run python examples/real_traces/build_corpus.py /tmp/recs.jsonl examples/real_traces/<domain>/traces.jsonl
```

`fetch_domain.py` knows the domains: `ip_weather | zip_weather | github_repo | word_assoc | pokemon`
(`weather_brief` has its own `fetch.py`).

## Scope

The data is real (live API responses; coordinates, weather, repo metadata, etc. genuinely vary across
instances). The workflow shapes are ones we defined, realistic structured tool sequences, not mined
from wild agent behavior; no public corpus of recurring structured agent traces avoids that. These corpora
show the compile path works on real structured data across several domains; they are not a breadth benchmark.
