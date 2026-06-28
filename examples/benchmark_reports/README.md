# Benchmark report artifacts

These are the compact, redacted JSON artifacts behind every number in
[`docs/results.md`](../../docs/results.md). They make each headline result *traceable*; the
heavy harness that produced the live runs (Modal sandboxes, real agent baselines, the
benchmarks' native evaluators) is not in this repo. See
[`docs/benchmark-methodology.md`](../../docs/benchmark-methodology.md) for the full measurement
basis, model snapshots, sample sizes, and the reproducible-vs-traceable boundary.

Each report carries a `schema_version` and a `measurement_basis` object describing how each
field was measured (`measured | recorded | estimated | assumed`).

## What's here

| Artifact | What it shows |
|---|---|
| `appworld_cross_instance_heldout.json` | held-out generalization |
| `appworld_cross_instance_multiapp_10of10_dev.json` | multi-app cross-instance after output-shape capture |
| `appworld_cross_instance_scaled_n120.json` | scaled train run: coverage + cross solves |
| `appworld_cross_instance_breadth_gpt54.json`, `…_gpt55.json` | second-model / breadth runs |
| `appworld_cross_instance_3of3.json` | small cross-instance run |
| `webarena_cross_instance_reddit_t27_heldout.json` | WebArena Reddit, held-out |
| `webarena_cross_instance_shopping_t226_heldout.json`, `…_t334_heldout.json` | WebArena shopping/Magento, held-out |
| `appworld_routine_run_5of5_n5.json` | same-task compile-and-replay (`$0` replay) |
| `appworld_three_arm_singleapp_spotify_n30_*.json` | partial-compilation (prelude) arm, n=30 |
| `appworld_template_overlap.json` | template-overlap analysis |
| `appworld_measured_smoke_*.json` | measured smoke run |
| `dogfood_hf_swe_agent.json` | mining real public agent traces |
| `executed_plan_refund_corpus.json` | executed-plan corpus report (toy refund domain) |
| `{appworld,tau_bench,workarena}_modal_report.json` | compact reports for the offline import demo |
| `{appworld,tau_bench,workarena}_modal_sample.jsonl` | sampled normalized traces referenced by those reports |

## Reproduce the offline pieces

```bash
# Import a committed compact report, then mine its repeated workflows ($0, offline)
uv run etch import benchmark-report examples/benchmark_reports/workarena_modal_report.json --db .etchplan.sqlite
uv run etch mine patterns --db .etchplan.sqlite --min-support 2
```

## Note on legacy tags (pre-rename, intentionally preserved)

These artifacts were recorded before the project was renamed to _etchplan_, so to keep them as
faithful records they still carry the older `aec.*` `schema_version` prefix and a
`modal_volume: "agent-efficiency-compiler-benchmark-results"` provenance field (the storage volume
the runs were written to at the time). The importer accepts the legacy `aec.*` schema prefix
transparently (it canonicalizes `aec.*` → `etchplan.*` on read). Only the format/provenance labels
are legacy, none of the measured numbers were touched.
