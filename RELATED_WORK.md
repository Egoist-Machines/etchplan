# Related Work & Positioning

_etchplan_ turns observed agent behavior into faster, cheaper, auditable execution. This note covers the closest reference points, what _etchplan_ takes from them, where it differs, and what the measurements show.

## [arXiv:2605.21470](https://arxiv.org/abs/2605.21470), Agent JIT Compilation (Stanford, 2026)

Winston, Wang, Mirhoseini, Kozyrakis. "Agent JIT Compilation for Latency-Optimizing Web Agent Planning and Scheduling." The closest published work to our thesis. It compiles a task description into a code plan over LLM-synthesized cached tools, statically verifies plans against declared tool pre/postcondition invariants (a tool call composes only if `post_i ⊇ pre_{i+1}`), cost-ranks candidate plans, and schedules serial/parallel/hedged execution. Headline: **10.4× speedup with +28% accuracy** over Browser-Use on REAL/WebArena apps; the invariant protocol cuts total failure rate from 80% to 43%. Their empirical finding, **~45-50% of web-agent errors are wrong action sequences**, motivates invariant and guard checks here.

What _etchplan_ takes from it:
- Declared-invariant tool manifests (`etchplan_core/schemas/manifest.py`, `etchplan_validator/static.py::check_invariant_composition`). Authors declare pre/postcondition facts; plan node order is statically checked for state-flow correctness. _etchplan_ treats these as complementary to guards learned from traces.
- Generate -> validate -> cost-rank (`etchplan_compiler/candidates.py`). Synthesis emits candidate plan variants; each is validated and ranked. Cost models rank candidates and are never reported as results; _etchplan_ ranks by executed-replay measured cost where possible.
- Measured end-to-end wins. Their result is measured accuracy + latency on a live environment. The AppWorld three-arm experiment uses the same bar.

Where _etchplan_ differs:
- Discovery from traces. Agent JIT requires a task description per request to JIT-compile. _etchplan_ mines repeated workflows out of production traces (gap-tolerant subsequence mining with support + divergence evidence, `etchplan_miner/`).
- Learned guards. _etchplan_ induces proceed/diverge invariants (bool, threshold, categorical) from traces (`etchplan_miner/flows.py::learn_guards`) alongside author-declared invariants.
- Mutation safety. _etchplan_ has a mutability taxonomy (read-only -> irreversible), idempotency keys, dry-run gates, a mutation gate before live writes, and an append-only audit log. Their worst case is a mis-ordered web action; ours includes irreversible business mutations such as refunds.
- Provenance discipline. Every number carries `measured | recorded | estimated | assumed`; validation runs carry a `measurement_mode`. Assumed numbers are not reported as findings.

## [arXiv:2601.22037](https://arxiv.org/abs/2601.22037), Agent Workflow Optimization / meta-tools (2026)

Abuzakuk, Kermarrec, Sharma, Veski, de Vos. "Optimizing Agentic Workflows using Meta-tools" (AWO). The closest published work to _etchplan_'s meta-tool path: it analyzes workflow traces to find recurring tool-call sequences and turns them into deterministic composite tools. The reported effect is modest and bounded: up to **~11.9% fewer LLM calls** and **+4.2pp** task success on AppWorld / VisualWebArena, with negative results on some models (-3.6pp). That is an aggregate workload number, not a single-routine best case.

What _etchplan_ takes from it:
- The meta-tool primitive: bundle a recurring, data-flow-connected sub-sequence into one deterministic call. Implemented as `etchplan_compiler/meta_tools.py::detect_meta_tool_spans` (boundary detection) + `compile_meta_tool`, surfaced by `etch yield`, compiled by `etch compile meta-tool`, and runnable through the MCP server. This recovers value from workflows that do not fully compile into a zero-call routine; the free-text glue stays with the agent.

Where _etchplan_ differs:
- Automated verification instead of expert review. AWO notes that deciding which sequences are semantically equivalent and safe to merge "requires domain knowledge about tool behavior, side effects, and return values". _etchplan_ uses executed-replay validation, the AST/osascript allowlist, an idempotency-keyed mutation gate, the self-replay control, and the shadow -> approve -> canary trust loop. A model may propose a bundle, but a wrong proposal fails replay/shadow and is never trusted. Meta-tools also exclude LLM steps; an LLM step is a boundary whose output becomes a caller-supplied parameter.
- Blended reporting. AWO's ~10-15% aggregate is the realistic reference for blended savings over a mixed workload. _etchplan_'s ~580x / `$0` headline is a per-recurring-routine best case. `etch yield` reports full-compile yield and meta-tool coverage so the mixed-workload picture is visible.

## [github.com/agent-jit/AgentJIT](https://github.com/agent-jit/AgentJIT)

An indie Go daemon that hooks Claude Code, has an LLM compile repeated tool sequences into shell-script "skills," and falls back silently on failure. It has no verification of compiled skills, no mutation safety, and its headline token-savings numbers are unmeasured. Two product ideas are worth carrying over:
- Harness-hook trace ingestion (`etchplan_ingest/claude_code_hook.py`, `etch hook install`, `etch import claude-hooks`): feed the compiler from daily agent use instead of only benchmarks.
- Per-plan ROI + lifecycle (`plan_stats` table, `etch plans stats`, drift kill-switch in the executor): track invocations/successes/fallbacks, deprecate stale plans, and disable a plan whose measured fallback rate trends past its policy.

## Our measured result after scaling

Single-app three-arm experiments on AppWorld (A: vanilla agent; B: mined prelude; C: hand-written generic prelude), gpt-5.5, 40 rounds, mine/eval on disjoint splits, native `world.evaluate()` verdicts. Headline run, **spotify, n=30** (`examples/benchmark_reports/appworld_three_arm_singleapp_spotify_n30_20260613T143923Z.json`):

| arm | solved | rounds | cost |
|---|---|---|---|
| baseline | 25/30 (83%) | 347 | $12.02 |
| prelude_injected (mined) | 27/30 (90%) | 279 | $7.97 |
| handwritten_prelude (generic) | **30/30 (100%)** | 326 | $9.55 |

- Partial compilation works: both preludes beat baseline on cost (-21% to -34%) and solve rate (83% -> 90-100%). This is the measured win. It is also the comparison the Stanford paper cannot make directly because it requires a task description per request, while the prelude here is built from workflows discovered in traces.
- Trace-mining's targeting did not beat a generic prelude. At n=30 the generic prelude solved the most (100% vs the mined prelude's 90%); the mined prelude won only on cost. An earlier n=20 snapshot showed B and C tied on solve with B cheaper, but that "mining beats generic" reading did not survive scaling.
- No cross-domain generalization: a second domain, `file_system` (n=3), had the mined prelude net-negative vs both baseline and generic. Its repeated work is task-specific mutating ops, not the discovery/auth that a prelude can absorb.

Per-task JIT, simplified and executed on AppWorld (n=5, gpt-5.5): 0/5 solved, 5/5 graceful fallback, ~$0.046/task (1 generation call). Scope caveat: this is neither a reproduction nor a refutation of Agent JIT. The paper was evaluated on REAL + WebArena (web/browser), not AppWorld (API tasks), and its mechanism is richer in two ways not implemented here: it synthesizes cached tools from traces that encode the data/page structure, and it retains runtime `ai_eval` calls for adaptive sub-decisions. Our version generates a mostly-static plan with partial-LLM nodes only for extraction/answer. On AppWorld, every plan had to guess the `show_account_passwords` response shape at generation time and got it wrong. Generation, validation, execution bridge, cost shape, and safety architecture all worked (zero forbidden mutations, zero crashes). The takeaway is about this static-leaning implementation on a data-rich API benchmark: a mostly-static compiled plan's cost win materializes only where workflows are structurally stable. A fair test of the paper's approach would require either REAL/WebArena browser infra or adding tool synthesis plus retained runtime adaptation. The product shape is a hybrid that attempts the compiled plan and falls back to the agent safely.

Synthesis: a cheap discovery/auth prelude (compiled or hand-written) is a real accelerator and can lift solve rate; the mining-specific contribution is, so far, an efficiency tweak that can cost solve rate and does not yet generalize across domains. We do not claim mining produces better preludes than a generic one. Establishing that is open work, likely needing per-task app/intent detection instead of cross-task frequency, and domains whose repetition is discovery-heavy. Cost is estimated from measured tokens; everything else is measured. In this mining/prelude arm, no compiled artifact solves tasks alone (`compiled_task_solving: not_implemented`); the prelude accelerates the agent. The separate trace-guided code-routine path does solve tasks alone at $0 replay; see `README.md` and `docs/results.md`.
