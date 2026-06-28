# Measured results

_etchplan_ compiles an agent's *repeated* workflows into guarded, deterministic routines that run behind a
fallback to the agent. These results carry provenance. Solve verdicts are `measured` by each benchmark's
native programmatic evaluator (AppWorld's `world.evaluate()`, WebArena's native checker); dollar costs are
`estimated` from measured tokens at published prices; replay cost is `$0` because a compiled routine makes
zero reasoning calls. Benchmarks: AppWorld (train + dev, gpt-5.5 and gpt-5.4) and WebArena (gpt-5.5).

> Every number carries a provenance label (`measured | recorded | estimated | assumed`). The compact JSON
> artifacts under [`examples/benchmark_reports/`](../examples/benchmark_reports) are the evidence behind each
> row. The heavy reproduction harness (Modal jobs, full benchmark adapters) lives in the research repo. This
> repo ships the artifacts and a local, offline benchmark-import demo (see *Reproduce*).

Methodology, model snapshots, and per-experiment sample sizes:
[benchmark-methodology.md](benchmark-methodology.md). The chart below is regenerated from the committed
artifacts by [`examples/figures/solve_rates.py`](../examples/figures/solve_rates.py).

![Cross-instance / held-out solve rates (measured)](../examples/figures/solve_rates.svg)

## Headline

| claim | number | evidence |
|---|---|---|
| Held-out cross-instance generalization (repair on a subset, test unseen siblings the repair loop never saw) | **4/4 held-out** + 6/6 repair-set, 6/6 self, 0/6 mismatch, determinism 6/6, $0 replay | `appworld_cross_instance_heldout.json` (gpt-5.5, dev) |
| Cross-domain held-out generalization (WebArena, a second app domain beyond AppWorld) | reddit **2/2 held-out**; shopping/Magento (authenticated) **4/4 held-out** across 2 of 3 same-routine templates (zero-repair, 0 mismatch; a 3rd period-aggregation template partial) | `webarena_cross_instance_{reddit_t27,shopping_t334,shopping_t226}_heldout.json` (gpt-5.5) |
| Cross-instance, multi-app, compile + repair-on-group (all dev templates: 4 spotify + 2 phone+venmo) | **10/10 cross, 6/6 self, 0/6 false-solves** @ $0 replay | `appworld_cross_instance_multiapp_10of10_dev.json` (gpt-5.5, dev) |
| Cross-instance, scaled train run (routine compiled from instance A solves a *different* instance B) | **7/9 targets** (7/7 among self-validated routines) | `appworld_cross_instance_scaled_n120.json` (train, n=120) |
| Latency: compiled replay vs agent | **~200 ms vs ~115,800 ms (≈580× faster)** | same run |
| Cost over reuse | break-even **≈1.07 reuses**; **9.3× cheaper @10, 18.7× @20** | `examples/cost_model/cost_model.json` |
| Determinism (each target replayed 2×) | **9/9 identical verdicts** | same run |
| Safety, false solves on an *unrelated* task | **0/7** | same run |
| Safety, adversarial routines blocked by the guards | **19/19** (14 code + 5 AppleScript), 0 false positives | `tests/unit/test_adversarial_guard.py` |
| Same-task replay (compile a task, re-solve it) | **5/5 @ $0 replay** | `appworld_routine_run_5of5_n5.json` |
| Breadth, same pipeline on a 2nd model (gpt-5.4) | **6/8 cross** (spotify 6/6, phone 0/2) | `appworld_cross_instance_breadth_gpt54.json` |
| Partial compilation, mined prelude vs baseline (spotify, n=30) | baseline **25/30 @ $12.02** → mined prelude **27/30 @ $7.97** (-34% cost, +solve) | `appworld_three_arm_singleapp_spotify_n30_20260613T143923Z.json` |
| Dogfood, mine real public agent traces | **130 repeated workflows** from 150 SWE-agent traces | `dogfood_hf_swe_agent.json` |

## What each experiment showed

Held-out generalization (measured). `appworld_cross_instance --split dev
--holdout 1 --repeats 2` (gpt-5.5; `appworld_cross_instance_heldout.json`). Each template's siblings are split:
the repair loop sees only self + the *repair set*; the remaining siblings are replayed **unseen**. Result:
**held-out 4/4** (each solved on both determinism repeats), repair-set cross **6/6**, self **6/6**,
`determinism_consistent` **6/6**, `mismatch_false_solves` **0/6**, compile **$0.52**, replay **$0**. The
held-out targets contributed **no** repair signal, so solving them is genuine generalization, not fitting.
(Held-out N is small, 4 targets.)

Cross-instance (the core claim). 8 same-template groups in 120 train tasks; the baseline agent seeded a
routine for **7/8** (coverage 87.5%, $3.01). All 7 passed the AST guard. Replayed on siblings: **7/9 cross
targets solved at $0**, **7/7 among the routines that passed the self-replay control**. One phone-template
routine ran cleanly but computed the wrong result, and its **self-replay also failed**, so the control flags
it *before* it would be trusted (in production, fallback to the agent covers it). Per-app: spotify 7/7,
phone 0/2. (`appworld_cross_instance_scaled_n120.json`.)

Multi-app after output-shape capture. The phone+venmo "find a contact, send money" templates
originally failed: the distiller resolved a cross-app phone→venmo join by guessing field names it never saw.
Fix: baseline collection records a **structural, value-redacted summary** of each round's observed output
(field *names* + a list/dict hint, never values, so no ids/tokens/passwords leak), and the distiller is told
to use the exact names for joins; plus a crash-first repair loop that leads with the traceback when a routine
crashed. After both, **all 6 dev templates** (4 spotify + both phone+venmo) compile, self-replay, and
generalize: **10/10 cross, 6/6 self, 0/6 false-solves** @ $0 replay (`appworld_cross_instance_multiapp_10of10_dev.json`).

Breadth across two models + self-repair. The same pipeline on gpt-5.5 *and* gpt-5.4, each with a 1-retry
self-repair loop: gpt-5.5 **7/9** cross, gpt-5.4 **6/8** cross; combined spotify 13/13. Replay is model-free
(zero reasoning calls), so the model only affects the one-time seed + compile. Self-repair fixed one routine in
each run. (`appworld_cross_instance_breadth_gpt55.json`, `appworld_cross_instance_breadth_gpt54.json`.)

Cross-domain (WebArena). The full trace-guided pipeline (collect → measured browser-agent baseline →
distill a `page.*` routine → AST-guard → replay) was run on WebArena's web/forum UI with its **native
programmatic evaluator**. Held-out: **reddit 2/2**, and authenticated **shopping/Magento 4/4 across 2 of 3
same-routine templates** (zero-repair, 0 mismatch; a 3rd period-aggregation template only partially). First
evidence the compiler generalizes on a genuinely different app domain.
(`webarena_cross_instance_{reddit_t27,shopping_t334,shopping_t226}_heldout.json`.)

Latency. Measured via libc `CLOCK_MONOTONIC` (AppWorld freezes the Python clock): compiled routine
**~200 ms** vs the agent's **~116 s** of reasoning rounds, about **580× faster** per recurring solve.

Cost / break-even. From measured anchors (agent **$0.47/solve**, compile **$0.034/template** one-time,
replay **$0**): pay one agent solve to seed + one compile, then replays are free. Break-even after the **first
reuse**; 9.3× cheaper by the 10th, 18.7× by the 20th. Chart: `examples/cost_model/break_even.svg`.

Determinism & safety. Each cross target was replayed twice; **9/9** gave identical verdicts. Each routine
was also replayed on an *unrelated* task, **0/7** false solves. Guard coverage: **19/19** adversarial routines
(shell-out, exec/eval, dunder escapes, network, destructive AppleScript) rejected by the AST / osascript
allowlists, **0** false positives (`tests/unit/test_adversarial_guard.py`).

Partial compilation (the prelude wedge). Independent of compiling whole routines, a cheap prelude mined
from traces (credentials + the workflow's specific API docs + a pre-performed login) accelerates the agent:
on spotify n=30, baseline 25/30 @ $12.02 → mined prelude 27/30 @ **$7.97** (-34% cost, +solve). Caveat
in [`RELATED_WORK.md`](../RELATED_WORK.md): a generic hand-written prelude did as well on solve rate, so the
mining-specific contribution here is an efficiency tweak, not a solve-rate win.
(`appworld_three_arm_singleapp_spotify_n30_20260613T143923Z.json`.)

Dogfood on real public agent traces. Pointed at 150 `nebius/SWE-agent-trajectories` rows: ingested
**4,092 tool events across 30 tools** and mined **130 repeated workflow skeletons**, the `edit`→`test` loop
dominates, exactly the recurring pattern _etchplan_ compiles. Tool-name skeletons + counts only; args and issue
text are dropped and redacted. (`dogfood_hf_swe_agent.json`.)

## The trust loop, on a real agent

Productization runs `etch run --registry --fallback` against arbitrary bound tools, wrapped in a
**shadow → approve → serve** trust loop (see [`examples/byo`](../examples/byo/README.md)). Pointed at a real
Claude Code capture (`etch import claude-hooks` → `etch mine patterns`: 1,819 events → 7 session traces → 23
repeated patterns, counts/tool-name shapes only), the histogram is `Bash`/`Edit`/`Read`/`Write` coding churn
and **all 55 mutating steps are non-idempotent**. `etch compile pattern` correctly **refuses** them
(`PlanSynthesisError: pattern has unbindable arguments`): a coding agent's step arguments are *free text* that
vary per instance and can't be parameterized into a deterministic routine.

Finding: import + mine close on real coding traces, but compile → run correctly does not, for a principled
reason. The compile→run loop applies to agents whose recurring work is **structured tool calls
with data-flow-bindable arguments** (AppWorld `apis.*`, WebArena `page.*`, real API/MCP integrations, what the
[BYO](../examples/byo/README.md) and [MCP](../examples/mcp/README.md) examples model), not to free-text coding
churn.

### Real structured workflows compile (live-API corpora)

_etchplan_'s sweet spot is a structured tool workflow with a caller-supplied entry and cross-step data flow.
The [`examples/real_traces/`](../examples/real_traces/) corpora demonstrate this on live data (not
the synthetic toy): six workflows over no-auth public APIs, **120 traces**, gathered by cheap agents calling
the APIs in parallel. Reproduce per domain with `etch yield --db <db> --min-support 3`:

| domain | workflow (over live APIs) | traces | compiles |
|---|---|---|---|
| `weather_brief` | geocode(city) → forecast → air_quality | 30 | 3-node, 0 model |
| `ip_weather` | geoip(ip) → forecast | 18 | 2-node, 0 model |
| `zip_weather` | postal(zip) → forecast | 18 | 2-node, 0 model |
| `github_repo` | get_repo(slug) → get_branch | 18 | 2-node, 0 model |
| `word_assoc` | related(word) → related(top) | 18 | 2-node, 0 model |
| `pokemon` | get_pokemon(name) → get_ability(url) | 18 | 2-node, 0 model |

**All six compile to zero-model-call routines, 100% yield, 0 `unbindable_arguments`.** In each, the entry
(city / ip / zip / repo / word / name) becomes a caller parameter and the downstream args flow from a prior
step's real output (e.g. `forecast.lat/lon` from `geocode`; `get_branch.branch` from `get_repo.default_branch`),
all value-varying across instances. Two binder changes unlocked this on real data (it previously refused all
six): the slotter now recognizes generic identifiers (IPs, UUIDs), and a **single-token caller value binds as
an `ambient` parameter** instead of refusing. (Scope: the data is live and real; the workflow shapes are ones
we defined, realistic structured sequences, not mined from wild agent behavior, see the corpus README.)

### Real coding traces still refuse

The same Claude Code capture (**31 sessions, 93 recurring workflows, 39 compile-attempted**) is the hard case,
and it still mostly refuses: **1 of 39 compiles, 38 refuse** (`unbindable_arguments`). The one that compiles is
a read-only `Read → Read` path workflow, its args are single-token file paths, a legitimate parameter. The 38
that refuse are `Edit`/`Bash`/`Write` workflows whose args are **multi-token free text** (code edits, shell
commands, prose) that genuinely can't be parameterized. That is the real discriminator the binder now applies:
a single-token value is a caller parameter (compiles); multi-token free text is churn (refuses). The boundary
holds: coding churn does not compile because its arguments are free text, not merely because they are
caller-supplied. Within the 38 refused workflows the meta-tool detector still finds **6 bundleable sub-sequences
(5 with value-varying flows)** recoverable with `etch compile meta-tool`; these are candidates that must clear
the shadow → approve trust loop before they serve.

The same picture holds on a public dataset. Streaming **60 `nebius/SWE-agent-trajectories` rows on Modal** (no
local download) through `etch import hf-agent-traces` gives 60 traces, 1,286 tool events, 22 distinct tools, and
**121 mined workflows** at support ≥ 3. Cluster-aware (semantic) mining splits them into two intent clusters by
dominant tool family: `edit_mixed` (49 traces, top sequence `search_dir → open → search_file → goto → edit →
pytest → submit`, the SWE-bench loop) and `ls_mixed` (11 traces). These are mined skeletons, not compiled
routines.

### Semantic-mining experiment (flat vs cluster-aware), three public datasets, on Modal

The roadmap asked whether clustering before mining (1) raises compile yield and (2) produces cleaner workflows
than flat mining; (3) how the heuristic labeler compares to model-supplied label overrides; and whether it holds
across more datasets. Measured by streaming each dataset on Modal (no local download) through the product
ingester and `etchplan_miner.semantic_mining`, computing compile yield with the same `compile_pattern` path as
`etch yield`. Reproduce: `uv run --with 'modal<1.5' modal run modal/semantic_mining_experiment.py::sweep
--dataset-size 300`.

| dataset (n=300 traces each) | distinct tools | flat purity → semantic | clusters | flat→semantic patterns | compile yield (flat / semantic) |
|---|---|---|---|---|---|
| `nebius/SWE-agent-trajectories` (8,150 events) | 51 | 0.017 → **0.113** | 27 | 469 → 1,696 | 6.2% / 4.2% |
| `nebius/SWE-rebench-openhands-trajectories` (19,484 events) | 5 | 0.003 → 0.007 | 2 | 774 → **14,747** | 0% / 0% |
| `nvidia/Open-SWE-Traces` (sweagent, 22,654 events) | 3 | 0.003 → 0.007 | 2 | 7,454 → 8,775 | 0% / 0% |

**Cleaner workflows: yes, when the tool vocabulary is wide.** On SWE-agent (51 distinct
tools) clustering by dominant tool family + read/write splits one monolithic `swe_agent_swebench` group into **27
recognizable intent clusters** (`edit_mixed`, 90 traces, the largest; `search_dir_mixed`, 51 traces = the
SWE-bench `search_dir → open → search_file → goto → edit → pytest → submit` loop; `edit_mutating`, 30 traces =
the `create → edit → edit → python → rm → submit` write/submit loop), and weighted *sequence purity* (the share
of a cluster's traces that follow its single most common tool sequence) rises ≈6.8× (0.017 → 0.113). On the
structured OpenHands / Open-SWE scaffolds, which use only 3–5
tools, every trace is already a near-unique variable-length loop of the same few tools (≈300 distinct sequences
for 300 traces), so clustering yields just 2 thin clusters and barely moves purity.

**Higher compile yield: no, in every dataset, for a structural reason.** Mining each cluster produces *more*
candidate workflows, so the compile-yield denominator grows faster than the compiled count (SWE-agent 6.2% →
4.2%; the others stay at 0%). On the 3–5-tool datasets it is dramatic: clustering exploded the OpenHands pattern
count from **774 to 14,747** because with so few tools, far more subsequences clear `min_support` inside each
cluster. The refusal reason is uniformly **`mutating_without_idempotency`**, not
`unbindable_arguments`. The HF ingester keeps only the redacted tool skeleton (args dropped), so there are zero
unbindable arguments and the binder's free-text gate never fires; these write-heavy loops refuse one gate later,
at the mutation-safety gate (`edit`/`python`/`rm`/`bash` are live mutations without idempotency keys). So coding
churn still doesn't compile, but via a *different* gate than the args-captured Claude Code path above (which
refuses on `unbindable_arguments`). Clustering moves neither gate; the handful that compile are read-only
prefixes.

**Heuristic vs model-supplied labels.** The heuristic labeler (dominant tool family + read/write; mean
confidence 0.80 on SWE-agent) was compared against `gpt-4o-mini` overrides choosing from a task-shaped
coding-intent vocabulary (`bug_fix_edit_test`, `code_search_navigation`, `test_run_debug`,
`repo_setup_exploration`, …) from the same redacted features. The model labeled essentially every trace
per dataset (297/300 on SWE-agent, 300/300 on each structured set), and the two labelings **never agree**
(cluster agreement 0.0 on all three datasets, now measured over the full SWE-agent sample of 297 distinct ids
instead of a collision-shrunk subset; see the provenance note below): they are orthogonal by construction, the
heuristic clusters by *which tool dominates*, the model by *what the agent was doing*. The model's intents are
coarser (on SWE-agent it collapses the heuristic's 27 tool-dominated clusters into 9), and swapping them in does
not raise purity or yield (SWE-agent purity drops 0.113 → 0.040 as the clusters coarsen, yield ~flat at 4.2% →
4.0%; the structured sets unchanged). So model overrides give more human-legible cluster names but, on
write-heavy coding traces, do not make compilation possible; the mutation gate is the binding constraint, not the
labels.

Synthesis: on coding-agent traces, cluster-aware mining improves workflow legibility (cleaner, named
per-intent clusters when the tool set is wide enough), not compile yield. The regime where
clustering should move yield is a *structured* tool/API/MCP workload whose arguments are bindable and whose
mutations carry idempotency keys, exactly the class the live-API corpora above compile at 100%, not coding
churn.

**Provenance note (trace-id collision, now fixed).** `nebius/SWE-agent-trajectories` reuses `instance_id`s
across rollouts. The SWE-agent ingester previously minted `hf_swe_<instance_id>` ids, which collided (300
streamed rows collapsed to 19 distinct ids); `convert_swe_agent_rows` now appends the row index
(`hf_swe_<instance_id>_<index>`) so every rollout is unique, and the SWE-agent numbers above are post-fix. The
collision touched three trace-id-keyed paths, so it moved more than the label sample: it (a) capped the
heuristic-vs-model agreement sample at 19 (now the full 297 overridden traces), (b) corrupted cluster
assignment in `group_traces_by_label`, so rollouts of one instance inherited a sibling's label (9 collapsed
clusters at weighted purity 0.050, versus 27 clusters at 0.113 once fixed), and (c) over-pruned maximal patterns
in `_prune_non_maximal` (which dedupes by supporting-trace-id set), undercounting them (340 → 736 flat/semantic
pre-fix versus 469 → 1,696 post-fix). Flat *sequence purity* (0.017) is genuinely id-independent and is
unchanged, as are both structured datasets (their converter already minted unique ids, so they are identical
pre- and post-fix). The Q1 conclusion is unchanged and slightly strengthened: on a wide tool vocabulary,
clustering is a workflow-legibility win, not a compile-yield win. The earlier n=60 "first run" and n=150 dogfood
SWE-agent figures elsewhere in this doc predate the fix and were not re-run.

## Caveats

- Generalization axis is bounded. AppWorld splits are scenario-disjoint
  (`appworld_template_overlap.json`: **0 shared templates** between train and dev), so cross-*split* held-out
  generalization isn't available; the same-template instances are **difficulty variations within a split**.
  Mitigation: routines re-derive every value at runtime (no hard-coded answer) and each target is scored by its
  **own** evaluator, so a memorized answer fails.
- Compiling requires one agent solve first. Not cheaper for a one-shot task; the win is on **recurring**
  tasks. All cost numbers include the seed solve.
- App breadth is the open frontier. Measured on AppWorld (two models, two splits) + WebArena (one model).
  AppWorld's same-template groups are concentrated in spotify + phone; WebArena adds reddit and
  shopping/Magento. Proving breadth further needs more same-template sources across more domains.
- Dogfood is on *public* traces so far. `nebius/SWE-agent-trajectories` is real third-party data, not our
  own usage; and as the trust-loop section notes, those coding workflows mine but do not compile.

## Reproduce (local, offline, $0)

```bash
# Cost curve (writes cost_model.json + break_even.svg)
uv run python examples/cost_model/break_even.py

# Adversarial-guard coverage stat
uv run --extra dev pytest tests/unit/test_adversarial_guard.py -q

# Optional benchmark demo: import a committed compact report, then mine its repeated workflows.
uv run etch import benchmark-report examples/benchmark_reports/workarena_modal_report.json --db .etchplan.sqlite
uv run etch mine patterns --db .etchplan.sqlite --min-support 2
```

The live benchmark runs that produced the AppWorld / WebArena solve numbers above (real agent baselines, native
evaluators, Modal sandboxes) require the heavy reproduction harness, which lives in the research repo. This
repo ships their artifacts so every number is traceable, plus the offline import/mine demo above.
