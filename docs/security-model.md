# Security model: what stops a routine from doing the wrong thing

This is the buyer-facing version of _etchplan_'s safety story, for a team evaluating it for production. The
mechanisms and where they live in the code are in [architecture.md](architecture.md); vulnerability
reporting and supported versions are in [SECURITY.md](../SECURITY.md).

## The guarantee, in one line

A compiled routine serves a result only after it passes the static and runtime guards. On failure, doubt, or
an unmodeled case, control falls back to your agent. A routine that fails validation is never executed, and
the proposer of a routine is never trusted: a wrong proposal fails a deterministic check before it reaches a
side effect.

## Threats and what stops each one

| If you worry that… | What stops it |
|---|---|
| A routine runs arbitrary or malicious code | An AST allowlist (`etchplan_validator/code_safety.py`) admits only environment APIs and safe builtins; `exec` / `eval` / `open` / dynamic-attribute escapes / OS / network are rejected before a routine can run. Desktop replay is gated by an analogous osascript allowlist. |
| A routine fires steps in a wrong or unsafe order | A static invariant check (`static.py`) verifies pre/postcondition flow before the routine is ever trusted. |
| A routine "works" in theory but is actually wrong | Executed-replay validation runs the routine over trace-derived cases and compares real outputs. It is measured, not estimated, and a mismatch routes to the agent. |
| A routine performs an irreversible side effect (refund, write, delete) | Mutations pass a mutation gate keyed on an idempotency key, over a mutability taxonomy (read-only to irreversible). No idempotency key, no mutation; control falls back instead. Mutations never substitute silently. |
| A routine silently degrades as the world changes | A drift kill-switch disables any plan whose measured fallback rate (over at least 10 runs) breaches its `max_fallback_rate`, routing back to the agent. |
| You can't tell what a routine did | Every tool call and every fallback decision is written to an append-only audit log. |
| A bad routine reaches production at all | It cannot serve until it shadows alongside the agent, passes an explicit human approval gate on the agreement evidence, and then passes a canary slice. |
| Your traces or secrets leave the machine | _etchplan_ is local-first: capture writes to `~/.etchplan/` and nothing is uploaded by default. The redact/export path applies secret/PII redaction and slotting before any trace or plan is shared. |

## Defense in depth

The guards are layered. Every candidate routine passes these checks before and during execution, and any
failure routes to the agent:

```
AST / osascript allowlist  ->  static invariant check  ->  executed-replay validation
   ->  runtime mutation gate (idempotency required)  ->  execute + append-only audit  ->  drift kill-switch
```

Each arrow is a place the routine can be rejected and handed back to the agent. The diagram with the reject
edges is in [architecture.md](architecture.md#safety-model-where-the-guards-sit).

## Trust before serving

No routine is trusted on day one. It moves `draft -> shadow -> approved -> canary -> served`, and any
drift pulls it back to draft:

- Shadow runs the routine beside your agent and records agreement (`match` / `mismatch` /
  `routine_fell_back` / `uncomparable`, never a false match) while still serving the agent.
- Approve is an explicit, git-tracked, reviewable edit to the plan that flips its approval status only
  once the shadow evidence clears the bar you set.
- Canary serves the approved routine to a stable hash-based slice of inputs and routes the rest to the
  agent.
- Drift kill-switch disables a routine whose fallback rate breaches policy.

## Limits

- Computer-use replay is preview. Desktop (macOS, `osascript`) and browser (Playwright, role/name
  locators) replay ride the same trust loop, but live replay is not CI-tested and is gated behind explicit
  `*_registry_live` opt-ins and per-substrate safety screens. Treat it as preview, not production.
- A model may propose; it never decides safety. An LLM can propose a routine or a meta-tool bundle, but
  the guarantee comes from the deterministic checks above, not from trusting the proposer.
- Raw `~/.etchplan/` capture is sensitive. Before redaction it can contain commands, file contents, and
  tool output. Treat the directory as sensitive; share only through the redact/export path.

Report any bypass of these guarantees privately per [SECURITY.md](../SECURITY.md).
