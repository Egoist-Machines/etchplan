# Figures

Reproducible charts built from the committed benchmark artifacts and the cost model, no hidden inputs.

| Figure | Generator | Shows |
|---|---|---|
| `solve_rates.svg` | `solve_rates.py` | cross-instance / held-out solve rates, with sample size (solved / total) on every bar |
| cost curve (`../cost_model/break_even.svg`) | `../cost_model/break_even.py` | cost to solve a recurring task K times (break-even) |

Regenerate:

```bash
uv run python examples/figures/solve_rates.py
uv run python examples/cost_model/break_even.py
```

Solve verdicts are measured by each benchmark's native evaluator; the generators read only
`../benchmark_reports/`. See [docs/benchmark-methodology.md](../../docs/benchmark-methodology.md) for the
measurement basis, model snapshots, and per-experiment N.
