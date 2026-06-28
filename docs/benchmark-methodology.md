# Benchmark methodology, what is and isn't reproducible from this repo

This repo ships the compact JSON artifacts behind every number in [`results.md`](results.md), plus an
offline import/mine/cost/guard demo. It does not ship the heavy harness that produced the live solve
numbers. This page spells out the boundary, measurement basis, model snapshots, and sample sizes.

## Measurement basis

Every number carries a provenance label:

- `measured`, observed by executing the compiled routine (solve verdicts come from each benchmark's
  *native* programmatic evaluator: AppWorld's `world.evaluate()`, WebArena's native checker).
- `recorded`, taken from ingested baseline agent traces.
- `estimated`, derived arithmetically from recorded values (e.g. USD from measured tokens at published
  prices).
- `assumed`, fixed constants (the quarantined `estimator_v0` path; never presented as a result).

Replay cost is `$0` by construction: a compiled routine makes zero reasoning calls. Latency is measured
wall-clock via libc `CLOCK_MONOTONIC`.

## Model snapshots

Solve/cost numbers are tied to specific model snapshots and are not reproducible against other snapshots:

| Label in artifacts | Snapshot | Used for |
|---|---|---|
| gpt-5.5 | `gpt-5.5-2026-04-23` | primary AppWorld + WebArena runs |
| gpt-5.4 | `gpt-5.4-2026-03-05` | second-model breadth run |

## What the boundary looks like

```mermaid
flowchart LR
    subgraph external["External research repo, NOT in this repo"]
      HARNESS["Modal sandboxes ·<br/>real agent baselines ·<br/>native evaluators<br/>(AppWorld / WebArena)"]
    end
    HARNESS --> ART["compact, redacted<br/>JSON artifacts"]
    subgraph here["This repo"]
      ART --> REPORTS["examples/benchmark_reports/*.json"]
      REPORTS --> IMPORT["etch import benchmark-report / -fixture"]
      IMPORT --> DEMO["offline mine / cost / guard demos ($0)"]
      REPORTS --> FIG["examples/figures/solve_rates.py -> .svg"]
    end
```

Reproducible here, offline at $0: importing the committed artifacts, mining their repeated workflows, the
cost-curve model, the adversarial-guard coverage test, and the solve-rate figure.

Not reproducible here: the live AppWorld / WebArena baselines and solve verdicts. Those require the heavy
harness (Modal sandboxes, full benchmark adapters, real agent baselines) that lives in a separate research
repo. The artifacts below make every headline number traceable; they do not make the live runs re-executable
from this repo alone.

## Sample sizes (read these, N is small)

| Experiment | Metric | Result | N | Model | Split | Artifact |
|---|---|---|---|---|---|---|
| AppWorld held-out generalization | held-out solved | 4/4 | 4 | gpt-5.5 | dev | `appworld_cross_instance_heldout.json` |
| AppWorld cross-instance, multi-app | cross solved | 10/10 | 10 | gpt-5.5 | dev | `appworld_cross_instance_multiapp_10of10_dev.json` |
| AppWorld cross-instance, scaled | cross solved | 7/9 | 9 | gpt-5.5 | train (n=120 tasks) | `appworld_cross_instance_scaled_n120.json` |
| AppWorld cross-instance, 2nd model | cross solved | 6/8 | 8 | gpt-5.4 | train | `appworld_cross_instance_breadth_gpt54.json` |
| WebArena reddit, held-out | held-out solved | 2/2 | 2 | gpt-5.5 |, | `webarena_cross_instance_reddit_t27_heldout.json` |
| WebArena shopping/Magento, held-out | held-out solved | 4/4 | 4 | gpt-5.5 |, | `webarena_cross_instance_shopping_t334_heldout.json`, `…_t226_heldout.json` |
| Same-task replay | solved @ $0 replay | 5/5 | 5 | gpt-5.5 |, | `appworld_routine_run_5of5_n5.json` |
| Partial compilation (prelude) | baseline → mined prelude | 25/30 → 27/30 | 30 | gpt-5.5 |, | `appworld_three_arm_singleapp_spotify_n30_20260613T143923Z.json` |
| Safety, false solves | false solves | 0/7 | 7 | gpt-5.5 |, | (in the cross-instance runs) |
| Safety, adversarial guards | rejected | 19/19 | 19 | n/a |, | `tests/unit/test_adversarial_guard.py` |

These are small-N, single-environment numbers. Treat them as existence proofs of cross-instance / held-out
generalization on the covered apps, not as population estimates. App breadth is the open frontier; see the
caveats in [`results.md`](results.md).

## Artifact index

The compact reports under [`examples/benchmark_reports/`](../examples/benchmark_reports) carry a
`schema_version` and a `measurement_basis` object documenting exactly how each field was measured. Key files:

| Artifact | What it shows |
|---|---|
| `appworld_cross_instance_heldout.json` | held-out generalization |
| `appworld_cross_instance_multiapp_10of10_dev.json` | multi-app cross-instance after output-shape capture |
| `appworld_cross_instance_scaled_n120.json` | scaled train run, coverage + cross solves |
| `appworld_cross_instance_breadth_gpt54.json` | second-model breadth (gpt-5.4) |
| `webarena_cross_instance_{reddit_t27,shopping_t334,shopping_t226}_heldout.json` | cross-domain held-out (WebArena) |
| `appworld_routine_run_5of5_n5.json` | same-task compile-and-replay |
| `appworld_three_arm_singleapp_spotify_n30_*.json` | partial-compilation prelude arm (n=30) |
| `dogfood_hf_swe_agent.json` | mining real public agent traces |
| `*_modal_report.json`, `*_modal_sample.jsonl` | compact reports + sampled traces for the offline import demo |

## Reproduce the offline pieces

```bash
# Cost curve (writes examples/cost_model/cost_model.json + break_even.svg)
uv run python examples/cost_model/break_even.py

# Solve-rate chart (reads the committed artifacts; writes examples/figures/solve_rates.{json,svg})
uv run python examples/figures/solve_rates.py

# Adversarial-guard coverage
uv run --extra dev pytest tests/unit/test_adversarial_guard.py -q

# Import a committed compact report, then mine its repeated workflows
uv run etch import benchmark-report examples/benchmark_reports/workarena_modal_report.json --db .etchplan.sqlite
uv run etch mine patterns --db .etchplan.sqlite --min-support 2
```
