# Architecture

_etchplan_ is a small pipeline of single-purpose Python packages under `packages/` (the `etchplan_*` namespace).
The public surface is the `etch` CLI. This document shows how the pieces fit together, how a routine is
approved for serving, and where the safety guards sit.

## Pipeline overview

Traces go in; a guarded, deterministic routine that runs behind a fallback to the agent comes out.

```mermaid
flowchart TB
    subgraph capture["Capture (optional)"]
      H["agent harness hooks<br/>(Claude Code / Codex / opencode)"] --> RAW["raw hook events<br/>~/.etchplan/"]
      D["macOS GUI capture<br/>(etch desktop capture, AX-bound)"] --> RAW
    end
    RAW --> ING["etchplan-ingest<br/>normalize · redact · slot"]
    JSONL["JSONL traces /<br/>benchmark fixtures"] --> ING
    ING --> STORE["etchplan-store<br/>.etchplan.sqlite"]
    STORE --> MINE["etchplan-miner<br/>repeated subsequences<br/>+ param-flow + learned guards"]
    MINE --> COMP["etchplan-compiler<br/>plan synthesis · candidate ranking ·<br/>code-routine distillation"]
    COMP --> VAL["etchplan-validator<br/>executed replay · static invariants ·<br/>AST / osascript guards"]
    VAL --> RUN["etchplan-runtime<br/>executor · registry · gated mutations · audit"]
    RUN -->|"guard fails / node errors"| FB["fallback: the original agent"]
    RUN --> AUD["append-only audit log"]
    FB --> AUD
```

### Package map

| package | role |
|---|---|
| `etchplan-core` | schemas (trace, pattern, plan, policy, manifest, audit), hashing, ids, paths |
| `etchplan-ingest` | trace import (JSONL, Claude Code / Codex / opencode hooks, macOS GUI capture, agent computer-use tool calls, benchmark fixtures), normalization, redaction, slotting |
| `etchplan-miner` | gap-tolerant repeated-subsequence mining, parameter-flow + guard learning |
| `etchplan-compiler` | plan synthesis, candidate ranking, code-routine distillation, serialization, computer-use routine plans (desktop / browser) |
| `etchplan-validator` | executed-replay validation, static invariant checks, AST / osascript / browser safety guards |
| `etchplan-runtime` | the deterministic executor, registry, guards, gated mutations, model backends, audit |
| `etchplan-store` | SQLite repository (traces, patterns, plans, shadow + plan stats) |
| `etchplan-cli` | the `etch` command |
| `etchplan-mcp` | the `etchplan-mcp` MCP server |
| `etchplan-actions` | the toy refund sandbox + executed-plan corpus, and the desktop / browser computer-use IR + registries |
| `etchplan-evals` | compile-safety reporting for the optional benchmark demo |

### MCP server (`etchplan-mcp`)

Run `etchplan-mcp` (needs the `mcp` extra) and register it in your agent harness. It exposes _etchplan_'s
own operations as tools, `etchplan_status`, `etchplan_mine`, `etchplan_compile`, `etchplan_plan_stats`, plus two ways to *serve* compiled work back to the agent:

- Meta-tools as named tools. Each plan compiled by `etch compile meta-tool` (registered under
  `~/.etchplan/meta_tools`) is exposed as its own callable bundle: `etchplan_list_meta_tools` lists them, and
  one `etchplan_mt_<name>` tool per bundle runs the whole data-flow-connected sub-sequence as a single
  deterministic call. Each `etchplan_mt_*` tool exposes only `inputs`, the plan path is closure-bound, so an
  agent can't redirect it at an arbitrary plan on disk. This is *additive* substitution: the agent chooses to
  call the bundle.
- Transparent proxy. `build_proxy_server` / `etch serve mcp-proxy` front an upstream MCP server and
  re-expose its tools by name, serving an approved single-call substitution on match and forwarding the rest
  upstream. A proxy is the one place transparent substitution works (a pre-tool hook can't return a synthetic
  result); it covers single calls only, behind approve-to-serve and a mutation gate. See
  [`proxy.py`](../packages/etchplan-mcp/etchplan_mcp/proxy.py).

## Trust loop: how a routine earns the right to serve

A compiled routine is never trusted on day one. It accumulates agreement evidence in shadow mode, passes an
explicit approval gate, ramps in via canary, and is automatically pulled if it starts drifting.

```mermaid
stateDiagram-v2
    [*] --> draft
    draft --> shadowing: etch run --shadow
    shadowing --> shadowing: record match/mismatch (serve the agent)
    shadowing --> approved: etch plans approve (evidence clears the bar)
    approved --> canary: etch run --canary
    canary --> served: ramp to 100%
    served --> draft: drift kill-switch (fallback rate breaches policy)
    canary --> draft: drift kill-switch
    approved --> draft: revoke (etch plans approve --status draft)
```

- `shadow` (`etch run --shadow`) runs the routine *alongside* your agent, records whether they agree
  (`match` / `mismatch` / `routine_fell_back` / `uncomparable`, never a false match), and serves the agent.
- `approve` (`etch plans approve --min-matches N --max-mismatch-rate R`) flips `metadata.approval_status`
  only once the accumulated shadow evidence clears your bar, a reviewable, git-tracked edit to the plan.
- `canary` (`etch run --require-approval --canary --canary-pct N`) serves the approved routine to a stable
  hash-based slice of inputs and routes the rest to the agent.
- Drift kill-switch: the executor disables a plan whose measured fallback rate (over >=10 runs) breaches its
  `max_fallback_rate`, routing back to the agent.

## Safety model: where the guards sit

Every routine passes the same checks before, and during, execution. Any failure routes to the agent; a routine
that fails validation is never executed.

```mermaid
flowchart TB
    P["candidate routine / ExecutionPlan"] --> AST["AST / osascript allowlist<br/>(no exec / eval / open / OS / network)"]
    AST -->|reject| FB["fallback to the agent"]
    AST -->|pass| STAT["static invariant check<br/>(pre/postcondition flow)"]
    STAT -->|reject| FB
    STAT -->|pass| REPLAY["executed-replay validation<br/>(trace-derived cases)"]
    REPLAY -->|"fails / mismatch"| FB
    REPLAY -->|passes| GATE["runtime mutation gate<br/>(idempotency key required)"]
    GATE -->|blocked| FB
    GATE -->|allowed| EXEC["execute + append-only audit"]
    EXEC --> DRIFT{"fallback rate<br/>over policy?"}
    DRIFT -->|yes| KILL["drift kill-switch:<br/>disable plan, serve the agent"]
    DRIFT -->|no| OK["served at $0 replay"]
```

The guard implementations live in `etchplan-validator` (`code_safety.py` AST allowlist, `static.py` invariant
composition) and the mutation gate / drift kill-switch live in `etchplan-runtime` (`executor.py`). See
[SECURITY.md](../SECURITY.md) for the threat model and what counts as a guard bypass.

## Roadmap (next steps)

The active forward edges, tracked here and summarized in the README:

- Real computer-use capture and replay. The full loop exists across two capture sources. Human capture
  (`etchplan_ingest.desktop_capture`, `etch desktop capture`): an event tap records real macOS
  GUI sessions and resolves each click to the accessibility element under the cursor (role, name, menu
  path) so actions bind to element NAMES, not pixels; an AX miss degrades to a flagged `pixel_click`.
  Agent capture (`etchplan_ingest.agent_capture`, `etch import agent-computer-use`) is the product
  path and the cleaner one: an agent already issues semantic actions, so capture is a hook on its
  computer-use tool calls (like the Claude Code hook), not an event tap. The `claude_in_chrome` adapter
  maps semantic browser calls to `browser_action` traces with zero pixel fallback; the `computer_tool`
  adapter maps the coordinate `computer` tool to `desktop_action` traces, degrading ungrounded coordinates
  to `pixel_click` (binding names there still needs AX grounding at capture time). Both mine like any other
  capture. Replay rides the plan trust loop: `compile_desktop_routine_to_plan` (`etch desktop
  compile-plan` / `etch browser compile-plan`) wraps a routine as an ordinary ExecutionPlan (one
  `desktop.execute` or `browser.execute` node behind a `mutation_gate`) through the shared `routine_plan`
  builder, inheriting shadow, approve, canary, drift kill-switch, and audit. Desktop replays live via
  `osascript` (`desktop_registry_live`); browser replays by re-issuing the semantic actions through a
  pluggable driver (`browser_registry`, validate-only by default; `browser_registry_live` uses a
  Playwright driver that locates elements by role/name, not coordinates, which is what avoids the
  post-navigate focus races). Each substrate has its own safety screen (`osascript_safety`,
  `browser_safety`). `--parameterize` lifts a routine's variable fields to plan inputs bound at run time,
  so one routine replays with fresh arguments (and a redacted captured value becomes an input instead of
  a baked placeholder). Remaining: GUI-aware shadow semantics for irreversible actions, and ergonomics
  for promoting a captured routine to a parameterized one. The live recorder needs a Mac with PyObjC +
  Accessibility and the live browser driver needs Playwright (neither CI-tested; authored captures and a
  fake driver stand in). See [examples/desktop_traces](../examples/desktop_traces/README.md).
- Semantic mining experiments (measured). `etchplan_miner.semantic_mining` labels each trace by intent
  (dominant tool family + read/write), clusters, then mines each cluster. Measured across three public
  agent-trace datasets streamed on Modal (`modal/semantic_mining_experiment.py`, 300 traces each): clustering
  improves workflow legibility (on the 51-tool SWE-agent set it splits one group into 27 recognizable
  intent clusters and lifts sequence purity ~6.8x; on 3-to-5-tool structured scaffolds it barely moves purity and
  can explode the pattern count), but not compile yield. The write-heavy coding loops refuse at the
  mutation-safety gate (`mutating_without_idempotency`) regardless of clustering, and `gpt-4o-mini` label
  overrides relabel clusters without unlocking compilation. The regime where clustering should move yield is a
  *structured* tool/API/MCP workload (bindable args, idempotent mutations), not coding churn. Full numbers and
  synthesis are in [results.md](results.md).
