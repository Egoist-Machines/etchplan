# `weather_brief`, a real, structured trace corpus

30 cities run through one recurring 3-step workflow over the live [open-meteo](https://open-meteo.com/)
APIs (no key, no auth), gathered by cheap agents calling the APIs in parallel. Real data; structured,
data-flow-connected tool calls. See the [parent README](../README.md) for the full set of real-API corpora.

## The workflow

```
user_message("<city>")
weather.geocode(name)            -> { latitude, longitude, country_code, timezone, ... }
weather.forecast(lat, lon)       -> current temperature / wind / humidity
weather.air_quality(lat, lon)    -> current pm10 / pm2_5
```

`forecast` and `air_quality` are called with the `lat`/`lon` that `geocode` returned. The 30 cities span six
continents, so those coordinates genuinely vary across instances.

## What it shows

It compiles to a zero-model-call routine (`etch yield --db <db> --min-support 3` → compiled, 0
`unbindable_arguments`). The city becomes a caller parameter (`weather.geocode.name`), and the four `lat`/`lon`
arguments flow from `geocode`'s real output, all value-varying across cities (genuine data dependencies).
Three deterministic API calls, zero model calls on replay.

## Regenerate

```bash
uv run python examples/real_traces/weather_brief/fetch.py /tmp/wx/batch.jsonl "Tokyo" "Paris" "Cairo" ...
uv run python examples/real_traces/build_corpus.py /tmp/wx/batch.jsonl examples/real_traces/weather_brief/traces.jsonl
uv run etch import jsonl examples/real_traces/weather_brief/traces.jsonl --db /tmp/wx.sqlite
uv run etch yield --db /tmp/wx.sqlite --min-support 3
```

(`fetch.py` is weather-specific; the other domains share `../fetch_domain.py`. `build_corpus.py` is shared.)

## Scope

The data is real (live open-meteo responses; coordinates/temperatures/PM vary per city). The workflow shape
is one we defined, a realistic structured sequence, not mined from wild agent behavior.
