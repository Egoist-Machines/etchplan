# Roadmap

This page tracks what we are building next, in more detail than the README summary.

## Real computer-use capture and replay (delivered; preview)

The loop is end to end from two capture sources.

Agent capture is the product path: an agent issues semantic actions, so `etch import
agent-computer-use` hooks its computer-use tool calls (Claude-in-Chrome semantic calls to
`browser_action` traces with zero pixel fallback; the coordinate `computer` tool to `desktop_action`,
degrading ungrounded clicks to a flagged `pixel_click`).

Human capture (`etch desktop capture`) records real macOS GUI sessions, resolving each click to the
accessibility element under the cursor, not pixels.

Both mine like any other capture. `etch desktop compile-plan` and `etch browser compile-plan` wrap a
recurring routine as an ordinary ExecutionPlan (one `desktop.execute` / `browser.execute` node behind a
`mutation_gate`), so live replay rides the same trust loop as plan execution (shadow, `etch plans
approve`, canary, drift kill-switch, audit). Desktop replays via `osascript`; browser replays by
re-issuing the semantic actions through a Playwright driver that locates elements by role/name (not
coordinates), behind explicit `*_registry_live` opt-ins and per-substrate safety screens. `--parameterize`
makes a routine replay with fresh per-call arguments.

Remaining: GUI-aware shadow semantics; the live recorder needs a Mac with PyObjC + Accessibility and the
live browser driver needs Playwright (not CI-tested). See
[examples/desktop_traces](../examples/desktop_traces/README.md).

## Semantic mining experiments (measured)

Cluster-aware mining (`etchplan_miner.semantic_mining`) labels each trace by intent (dominant
tool family + read/write), clusters, then mines each cluster. Measured on three public agent-trace
datasets streamed on Modal (`modal run modal/semantic_mining_experiment.py::sweep`, 300 traces each):
clustering improves workflow legibility, not compile yield. On SWE-agent (51 tools) it
splits one monolithic group into 27 recognizable intent clusters and lifts sequence purity ~6.8x
(0.017 to 0.113); on 3-to-5-tool structured scaffolds (OpenHands, Open-SWE) it barely moves purity and can
explode the pattern count (774 to 14,747). Compile yield does not improve in any dataset, the write-heavy
coding loops refuse at the mutation-safety gate (`mutating_without_idempotency`) regardless of clustering,
and `gpt-4o-mini` label overrides only relabel clusters; they do not make compilation possible. See
[results.md](results.md). The regime where clustering should move yield is a *structured* tool/API/MCP
workload, not coding churn.
