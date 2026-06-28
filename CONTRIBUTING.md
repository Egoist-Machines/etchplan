# Contributing to _etchplan_

Thanks for your interest. _etchplan_ compiles repeated agent workflows into guarded, auditable, deterministic routines. Contributions are welcome.

## Developer Certificate of Origin (DCO)

We use the [DCO](https://developercertificate.org/) (not a CLA). Sign off every commit:

```bash
git commit -s -m "your message"
```

This adds a `Signed-off-by:` line certifying you wrote the change, or have the right to submit it, under the project's Apache-2.0 license. PRs without sign-off cannot be merged.

## Development setup

```bash
uv sync --extra dev
uv run --extra dev pytest        # the full suite must stay green
uv run etch --help               # the CLI
```

## Project layout

- `packages/etchplan-*`, the engine: core schemas, ingest, miner, compiler, runtime, validator, store, actions, evals, cli. Each directory `packages/etchplan-<x>/` contains the importable module `etchplan_<x>`. (Legacy `aec_*` import paths still resolve via a temporary compatibility shim, see [`docs/development.md`](docs/development.md).)
- `examples/`, runnable examples (`toy_refund_agent`, `byo`, `mcp`) and committed, compact benchmark artifacts under `examples/benchmark_reports/`.
- `docs/`, measured results ([`docs/results.md`](docs/results.md)), benchmark methodology ([`docs/benchmark-methodology.md`](docs/benchmark-methodology.md)), and architecture ([`docs/architecture.md`](docs/architecture.md)). The heavy reproduction harness (Modal jobs, full benchmark adapters) lives in a separate research repo, not here.
- `tests/`, `unit/` and `integration/` suites; keep them green (`uv run --extra dev pytest`).

## Adding a new agent harness (the most common contribution)

Trace ingestion has a single seam: build a raw-trace dict and call
`normalize_trace(raw, source="<harness>")` (`packages/etchplan-ingest/etchplan_ingest/normalizer.py`), it handles redaction, slotting, fingerprinting, and validation for you. Model a new adapter on `packages/etchplan-ingest/etchplan_ingest/claude_code_hook.py`, and wire an `etch import <harness>` command in `packages/etchplan-cli/etchplan_cli/main.py`.

## Measurement provenance

Keep reported numbers tied to their measurement basis.

- Every reported number must carry provenance: `measured | recorded | estimated | assumed`. Never present `assumed`/`estimated` numbers as results.
- Never commit raw traces, transcripts, credentials, or benchmark downloads; commit only compact, redacted, labeled artifacts (see `examples/benchmark_reports/`).

## Pull requests

- Keep changes focused; add or extend tests; keep the suite green.
- Match the surrounding code style.
- State what you measured, if anything.

By contributing, you agree your contributions are licensed under Apache-2.0.
