# CLI reference (`etch`)

Run from a checkout as `uv run etch <command> ...`. This page summarizes the commands; the authoritative,
always-current help is `uv run etch <command> --help`.

Every command that touches the local store takes `--db PATH` (default `.etchplan.sqlite` in the working
directory).

## First run & health

| Command | What it does |
|---|---|
| `etch demo` | Run the whole offline loop on a bundled example (import → mine → compile → validate → run) in a throwaway temp dir. No agent, no keys, $0, the fastest way to see it work. |
| `etch doctor [<claude-code\|codex\|opencode>]` | Check that capture is wired and actually flowing: hook/plugin installed, events landing, DB receiving traces, `etch` on PATH. Flags the Codex untrusted-hook and opencode plugin-dir (`plugin` vs `plugins`) gotchas. `etch setup <harness> --status` runs the same check. |
| `etch yield [--harness H] [--db PATH] [--out FILE] [--min-support N] [--min-compile-support N]` | Measure natural compile yield on a real workload: of the workflows that recur, how many compile into routines, and why the rest refuse. See [measuring-yield.md](measuring-yield.md). Measures only, serves nothing. |

## Capture & import

| Command | What it does |
|---|---|
| `etch hook install <claude-code\|codex\|opencode> [--write]` | Install local trace capture for an agent harness. `--write` (claude-code only) merges the hook into `~/.claude/settings.json` (a backup is written first). |
| `etch import jsonl <path> [--db]` | Import normalized traces from a JSONL file (one raw trace per line). |
| `etch import claude-hooks [path] [--db]` | Normalize captured Claude Code sessions into traces (default `~/.etchplan/hook_events.jsonl`). |
| `etch import codex-hooks [path] [--db]` | Normalize captured Codex sessions into traces. |
| `etch import opencode [path] [--db]` | Normalize captured opencode sessions into traces. |
| `etch import benchmark-fixture <path> --benchmark <tau_bench\|appworld\|workarena> [--db]` | Import a small benchmark smoke fixture. |
| `etch import benchmark-report <path> [--db]` | Import normalized trace samples from a compact benchmark report. |
| `etch import desktop-capture <path> [--db]` | Normalize recorded macOS GUI sessions (from `etch desktop capture`) into `desktop_action` traces, bound to accessibility-element names. |
| `etch import agent-computer-use <path> --adapter <claude-in-chrome\|computer-tool> [--app] [--db]` | Hook an agent's computer-use tool-call log into traces: semantic browser calls -> `browser_action` (no pixel fallback), or the coordinate `computer` tool -> `desktop_action`. |

## Inspect

| Command | What it does |
|---|---|
| `etch traces list [--db]` | List stored traces with workflow + cost info. |
| `etch traces show <trace_id> [--db]` | Show one trace and its event sequence. |
| `etch patterns show [pattern_id] [--db]` | Show mined patterns (all, or one by id). |
| `etch plans stats [--db] [--stale-after-days N]` | Per-plan ROI/lifecycle stats (invocations, fallback rate, stale/drift flags). |

## Mine → compile → validate → run

| Command | What it does |
|---|---|
| `etch mine patterns [--db] [--out FILE] [--min-support N]` | Mine repeated workflow patterns from stored traces. |
| `etch compile pattern [patterns.json] [--pattern-id <id>\|top] --out <plan.yaml> [--db] [--rank-with-replay]` | Compile a pattern into a guarded `ExecutionPlan`. Omit `--pattern-id` (or pass `top`) to auto-pick the highest-support pattern that compiles; omit `patterns.json` to read patterns from `--db`. `--rank-with-replay` picks the safest-then-cheapest candidate by executed replay. Mutating steps without idempotency are refused. |
| `etch compile meta-tool [patterns.json] [--out FILE] [--db] [--min-support N] [--allow-mutation]` | Compile the best bundleable sub-sequence (a meta-tool) from workflows that won't fully compile: a data-flow-connected run of steps becomes one deterministic call, with out-of-span flows and free-text args promoted to caller params. Also registers the plan under `~/.etchplan/meta_tools` so the MCP server exposes it as a callable bundle. Mutating bundles are held back unless `--allow-mutation`. |
| `etch validate plan <plan> [--db] [--out FILE]` | Validate a plan by executing it over trace-derived replay cases (measured), falling back to the labeled estimator otherwise. |
| `etch run <plan> --input <input.json> [--db] [--audit FILE] [--registry m:attr] [--fallback m:attr] [--shadow] [--comparator m:attr] [--require-approval] [--canary] [--canary-pct N] [--harness H] [--session-id S]` | Execute a plan in the deterministic runtime (guards + gated mutations + fallback + audit). Bring your own tools with `--registry`/`--fallback`. `--harness`/`--session-id` tag the savings-ledger rows. |

## One-time setup, savings report & live serving

| Command | What it does |
|---|---|
| `etch setup <claude-code\|codex\|opencode> [--write] [--serve plan.json:module:attr] [--serve-tool TOOL] [--enforce]` | One-time install: the capture hook plus a session/turn-end auto-pipeline and, where supported, a live statusline (Claude Code) or in-TUI toast (opencode). `--serve` also wires a PreToolUse live-serve hook for an approved routine. Dry-runs without `--write`. |
| `etch mcp install [--client claude-code\|claude-desktop\|cursor\|codex\|all] [--write] [--name NAME] [--registry m:attr] [--command CMD]` | Register the `etchplan-mcp` server with an agent so it can call _etchplan_ (mine / compile / status / run a meta-tool) over MCP. Writes the standard server entry into the client's config (project `./.mcp.json` for Claude Code, the user config JSON for Claude Desktop and Cursor, `~/.codex/config.toml` for Codex), backing up an existing file first. Dry-runs without `--write`. `--registry` binds compiled meta-tool bundles to your callables via `ETCHPLAN_REGISTRY`. Needs the `mcp` extra. |
| `etch mcp list` | Show the resolved server launch command and, per client, the config path and whether _etchplan_ is already registered. |
| `etch ingest [--harness H] [--db] [--events FILE] [--min-support N] [--min-compile-support N] [--report-format terminal\|json\|none] [--no-capture-outputs]` | One-shot capture → mine → compile(draft) → report pipeline (what the session/turn-end hook runs). Free-text coding patterns mine but correctly refuse to compile. By default it records redactable structured tool outputs (field paths + values truncated to 200 chars, then secret/PII-redacted and slotted) so cross-step data-flow bindings can be learned from real sessions; pass `--no-capture-outputs` to store only a length+hash. Everything stays in the local DB. See [measuring-yield.md](measuring-yield.md). |
| `etch report [--db] [--format terminal\|statusline\|json\|notify\|html] [--plan-id ID] [--out FILE] [--open]` | Show money + time saved from the `run_savings` ledger. Every figure carries its basis + provenance (exact only under a declared basis; a subscription saves quota, not dollars). `--open` opens the HTML report / fires the OS notification. |
| `etch serve <plan> --registry m:attr [--fallback m:attr] [--harness H] [--db] [--enforce] [--match-tool TOOL] [--input FILE]` | Hook-driven live serving of an approved routine. Reads the hook event on stdin; advise-only (inject the answer) by default, `--enforce` blocks the tool + serves the answer. No pre-hook can return a synthetic tool result, so that is the ceiling. |
| `etch serve mcp-proxy --upstream m:attr [--substitutions DIR] [--enforce]` | Run an MCP proxy in front of an upstream MCP server. A proxy is the server from the agent's view, so it can return a synthetic result. Serves approved single-call substitutions on match and forwards everything else upstream. `--upstream` is a `module:attr` factory returning `(call, tool_names)`. Substitutes single calls only; multi-step bundles are exposed as named tools instead. Mutations never substitute without `--enforce`. Needs the `mcp` extra. |

## Per-task JIT

| Command | What it does |
|---|---|
| `etch jit run "<task>" --catalog FILE --generator m:attr [--registry m:attr] [--input FILE] [--fallback m:attr] [--no-cache] [--cache-dir DIR]` | Generate a plan for one task with a BYO `--generator`, validate it against the tool `--catalog`, then execute it, or fall back. The plan runs only if it calls catalog tools, parses as a valid `ExecutionPlan` (mutation-safety enforced), and passes static + invariant checks. Validated plans are cached by (task text, catalog) under `~/.etchplan/jit_cache`, so a repeat task skips the generator. Per-run argument values go in `--input`; distinct task text generates a distinct plan. |

## Trust loop & sharing

| Command | What it does |
|---|---|
| `etch run ... --shadow` | Run the routine alongside your agent, record agreement, serve the agent (gather trust evidence). |
| `etch plans approve <plan> [--db] [--status approved\|draft] [--min-matches N] [--max-mismatch-rate R] [--out FILE]` | Approve-to-trust gate: flips `metadata.approval_status` only when shadow evidence clears your bar. |
| `etch redact <file> [--out FILE] [--jsonl]` | Redact secrets/PII and slot identifiers in a trace/plan/hook-events file before sharing. |

## Desktop computer-use (macOS, preview)

| Command | What it does |
|---|---|
| `etch desktop capture [--out FILE] [--seconds N] [--session-id S]` | RECORD a live macOS GUI session into a raw-capture trace, resolving each click to the accessibility element under the cursor (names, not pixels). Needs the `desktop` extra (PyObjC) and Accessibility permission. |
| `etch desktop check [--execute]` | Validate (or run, with `--execute`) a read-only probe that confirms macOS grants this process control. |
| `etch desktop run <actions.json> [--execute] [--approve-mutations]` | Compile a desktop routine to guarded AppleScript and validate it; `--execute` runs it live via `osascript`. |
| `etch desktop compile-plan <actions.json> [--name N] [--parameterize] [--out FILE]` | Wrap a desktop routine as an `ExecutionPlan` (one `desktop.execute` node behind a `mutation_gate`) so live replay rides the plan trust loop. Run it with `--registry etchplan_actions.desktop_registry:desktop_registry` (validate-only) or `:desktop_registry_live` (live control). `--parameterize` lifts variable fields to plan inputs bound via `etch run --input`. |

## Agent web computer-use (browser, preview)

| Command | What it does |
|---|---|
| `etch browser compile-plan <actions.json> [--name N] [--parameterize] [--out FILE]` | Wrap a browser routine (`[{"op": navigate\|click\|type\|key\|fill\|select, "args": {...}}, ...]`) as an `ExecutionPlan` (one `browser.execute` node behind a `mutation_gate`) so replay rides the plan trust loop. Run it with `--registry etchplan_actions.browser_registry:browser_registry` (validate-only) or `:browser_registry_live` (re-issues the actions via a Playwright driver). `--parameterize` lifts typed fields to inputs bound via `etch run --input`. |

See [architecture.md](architecture.md) for how these stages fit together and the trust-loop state machine.
