# Bring your own agent, `etch run` with your tools

`etch run` executes a compiled `ExecutionPlan` in the deterministic runtime (guards + gated mutations +
audit + fallback). This example binds your tools and your agent to a plan, no benchmark, no
external services, so you can see the full loop on a machine with nothing installed but this repo.

The toy workflow: look up a city's weather via a custom tool, guard that it was actually found (an
unknown city routes to your fallback agent instead of guessing), convert to Fahrenheit with a deterministic
function, and return a structured result.

## Run it

```bash
# Known city -> runs deterministically, $0 model calls, structured output.
uv run etch run examples/byo/plan.json --input examples/byo/input.json \
    --registry examples.byo.my_tools:build_registry --fallback examples.byo.my_tools:my_agent

# Unknown city -> the guard fails and your fallback agent handles it (audited).
printf '{"city": "Atlantis"}' > /tmp/atlantis.json
uv run etch run examples/byo/plan.json --input /tmp/atlantis.json \
    --registry examples.byo.my_tools:build_registry --fallback examples.byo.my_tools:my_agent
```

The first prints `"status": "success"` with `"structured": {"city": "London", "condition": "cloudy",
"fahrenheit": 53.6}` and `model_node_calls: 0`. The second prints `"status": "fallback"`,
`"reason": "unknown_city"`, and `"agent_result"` from your `my_agent`, the routine refused to guess and
handed control back to the agent, with both the lookup and the fallback decision in the `audit` trail.

## The three pieces

[`my_tools.py`](my_tools.py) is the whole integration surface:

| Piece | What it is | `etch run` flag |
| --- | --- | --- |
| `build_registry()` | binds tool/function names (as the plan references them) to your callables | `--registry examples.byo.my_tools:build_registry` |
| `my_agent(inputs, reason=...)` | your original agent; invoked on any guard failure / node error | `--fallback examples.byo.my_tools:my_agent` |
| `build_plan()` → [`plan.json`](plan.json) | the compiled routine (here hand-written; in production, `etch compile pattern` emits it) | the plan-path argument |

`--registry` resolves to an `etchplan_runtime.registry.Registry` (or a zero-arg factory returning one);
`--fallback` resolves to any `callable(inputs, reason=...)`. Both use a `module:attribute` spec and are
imported from your current directory.

## Make it yours

Swap `weather.current` / `to_fahrenheit` for your real tools (API clients, MCP tool wrappers, DB calls) in
`build_registry`, point `my_agent` at your real agent, and replace `plan.json` with a plan `etch compile`
produced from your mined workflow. The trust properties come for free from the runtime:

- Deterministic on the compiled path, with $0 model calls (`model_node_calls: 0`).
- Guarded: every `guards: [{assert, reason, on_fail}]` that fails routes to your fallback instead of
  returning a wrong answer. Mutating tools can also carry a `policy.check` gate.
- Audited: every tool call and fallback decision is recorded (`--audit out.jsonl` to persist it).
- Fail-safe: any node error or guard failure falls back to your agent; the deterministic routine never
  silently substitutes for it.

## Trust loop: shadow → approve → serve

A compiled routine should earn the right to serve. The loop:

```bash
# 1. SHADOW: run the routine AND your agent on every call, record whether they agree, serve the agent.
#    The routine is gathering evidence, it is never trusted for the served answer yet.
uv run etch run examples/byo/plan.json --input examples/byo/input.json \
    --registry examples.byo.my_tools:build_registry --fallback examples.byo.my_tools:my_agent --shadow
#    -> "status": "shadow", "served": "agent", "shadow": {"verdict": "match", ...}; the agreement is in `audit`.

# 2. APPROVE: once the agreement evidence convinces you, set the plan's approval status (a reviewable,
#    git-tracked edit to the artifact).  metadata.approval_status: approved

# 3. SERVE: with --require-approval, an approved routine serves directly ($0, behind the same guards);
#    a still-draft routine refuses to serve and routes to your agent instead.
uv run etch run examples/byo/plan.json --input examples/byo/input.json \
    --registry examples.byo.my_tools:build_registry --fallback examples.byo.my_tools:my_agent --require-approval
```

The shadow verdict is `match` / `mismatch` when outputs are comparable, `routine_fell_back` when the
routine declined, and `uncomparable` when it cannot tell, it never reports a false `match`. The default
compares the routine's `structured` output to your agent's `structured`; pass `--comparator module:attr`
(a `callable(routine_result, agent_result) -> bool`) for domain-specific equality.

> The plan here is hand-written so the example is self-contained. The real pipeline mines this from your
> agent's traces: `etch import` → `etch mine patterns` → `etch compile pattern` → `etch validate plan` →
> `etch run`. See the [top-level README](../../README.md#quickstart).
