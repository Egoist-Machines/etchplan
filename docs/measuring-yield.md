# Measuring natural compile yield

The benchmarks (AppWorld, WebArena) prove the *mechanism*: when a structured recurring workflow
exists, _etchplan_ compiles it into a deterministic routine that generalizes and replays at `$0`. They
do not answer the question that decides whether _etchplan_ fits a given workload:

> Of the workflows that actually recur in my agent's real usage, what fraction compile into routines?

`etch yield` measures exactly that, on real captured traces, with no benchmark and nothing served.
It mines the repeated workflows, attempts to compile each, and reports how many compiled and *why* the
rest refused.

## Run it

On a real workload you are already capturing (after `etch setup <harness> --write` and some real
usage):

```bash
etch yield --harness claude-code --out yield.json     # also: codex | opencode
```

On traces you already have in a DB, for example imported from JSONL or a benchmark report:

```bash
etch import jsonl my_traces.jsonl --db work.sqlite
etch yield --db work.sqlite --out yield.json
```

Useful flags: `--min-support N` (how many times a workflow must repeat to count as recurring; default
2), `--min-compile-support N` (only attempt to compile workflows at/above this support; default 3),
`--format json`.

## Read it

```
┌─ _etchplan_, compile yield ───────────
│ traces evaluated:    240
│ recurring workflows: 31  (support ≥ 2)
│ compile-attempted:   12  (support ≥ 3)
│ compiled:            5   →   compile yield: 42%  (5/12)
│ refused, by reason:
│   unbindable_arguments ×6, free-text args that can't be bound …
│   mutating_without_idempotency ×1, a live mutation without an idempotency key
│ top recurring workflows:
│   ▸ refund_lookup (support 14), compiled ✓
│   ▸ ticket_triage (support 9), refused: unbindable_arguments
└─────────────────────────────────────────
```

- `compile yield` is the headline: `compiled / compile-attempted`. Track it over
  time and to report when describing real-world fit.
- `refused, by reason` is the diagnostic. The buckets:
  - `unbindable_arguments`, step arguments are free text that can't be derived from inputs or prior
    outputs. This is the coding-churn signature: a coding agent's `Bash`/`Edit` arguments vary
    per task and aren't bindable, so they (correctly) don't compile.
  - `mutating_without_idempotency` / `missing_mutation_gate`, a live mutation lacks the safety
    affordances the runtime requires; fixable by adding an idempotency key / gate to the tool.
  - `unresolved_binding`, a specific argument had no resolvable data-flow source.
  - `no_tool_calls`, the workflow had no executable tool steps.

## What "good" looks like, and what to do next

High yield on a structured workload: shadow the compiled routines before trusting them. `etch run <plan>
--shadow` accumulates agreement evidence, then `etch plans approve`, then serve.

Near-zero yield dominated by `unbindable_arguments`: the workload is free-text/coding churn. Use _etchplan_ on
a structured workload instead: an MCP-based agent, an API-orchestration agent, or browser automation, where
arguments are bindable. MCP is the cleanest fit because its tools are typed and structured.

## Expectations

Coding agents (Claude Code / Codex / opencode doing edit→test loops) reliably yield ~0%, confirmed on
multiple real captures. That is the boundary. _etchplan_'s value is on recurring, structured tool/API/MCP
workflows, and `etch yield` is how you check whether a given workload is in
that class *before* investing in the shadow → approve → serve loop.
