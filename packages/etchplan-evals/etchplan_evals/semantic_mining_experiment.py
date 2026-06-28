# SPDX-License-Identifier: Apache-2.0
"""Semantic-mining experiment harness, answers the roadmap's three open questions.

Roadmap (README + docs/architecture.md): cluster-aware (semantic) mining labels each trace by intent,
clusters, then mines each cluster. Open questions:

  Q1. Does clustering *before* mining raise compile yield and produce cleaner workflows than flat mining?
  Q2. How good is the heuristic labeler versus model-supplied label overrides?
  Q3. Does it hold across more public agent-trace datasets (streamed on Modal, not downloaded)?

This module is the measurement layer. It is pure over a ``list[Trace]`` (so it is unit-testable without
Modal or a network), and the Modal driver (``modal/semantic_mining_experiment.py``) feeds it traces it
streams in the cloud. It is a tracked product module (the flat-vs-semantic measurement behind
``etch mine semantic-experiment``); the Modal sweep driver that streams the public datasets is the
gitignored benchmark scaffolding under ``modal/``.

Definitions used here:
  * **compile yield** = compiled / compile-attempted, the same metric as ``etch yield`` (reuses
    ``etchplan_compiler.planner.compile_pattern`` and the CLI's refusal bucketing).
  * **cluster quality** = how cohesive each mined group is, measured by *sequence purity* (share of a
    group's traces that follow its single most common tool sequence) and *distinct sequences per group*.
    Flat mining has one group (the dataset's single ``workflow_hint``); semantic mining has one per label.
"""

from __future__ import annotations

from collections import Counter
from typing import Any

from etchplan_compiler.meta_tools import detect_meta_tool_spans
from etchplan_compiler.planner import PlanSynthesisError, compile_pattern
from etchplan_core.schemas.pattern import Pattern
from etchplan_core.schemas.trace import Trace
from etchplan_miner.semantic_mining import (
    group_traces_by_label,
    label_traces,
    mine_semantic_workflows,
    summarize_labels,
)
from etchplan_miner.sequence_mining import mine_patterns

# --------------------------------------------------------------------------------------------------
# Compile yield (Q1), reuses the exact compile + refusal-bucketing logic behind `etch yield`.
# --------------------------------------------------------------------------------------------------


def _refusal_category(message: str) -> str:
    """Bucket a compile-refusal message into the same coarse reasons the CLI's `etch yield` uses."""
    m = message.lower()
    if "unbindable" in m:
        return "unbindable_arguments"
    if "idempotency" in m:
        return "mutating_without_idempotency"
    if "mutation_gate" in m:
        return "missing_mutation_gate"
    if "no executable tool" in m:
        return "no_tool_calls"
    if "binding" in m:
        return "unresolved_binding"
    if "only supports" in m or "no domain" in m:
        return "no_domain_compiler"
    return "other"


def compile_yield(patterns: list[Pattern], min_compile_support: int = 3) -> dict[str, Any]:
    """Attempt to compile each recurring pattern; tally compiled vs refused + meta-tool salvage.

    Mirrors ``etchplan_cli.main._compute_yield`` so the experiment's yield numbers are the same metric
    the product reports, just computed over an arbitrary pattern set (flat or per-cluster).
    """
    attempted = [pattern for pattern in patterns if pattern.support >= min_compile_support]
    compiled = 0
    refused = 0
    histogram: dict[str, int] = {}
    flow_bindings = 0
    meta_tool_spans = 0
    meta_tool_varying = 0
    for pattern in attempted:
        try:
            compile_pattern(pattern)
        except (PlanSynthesisError, ValueError) as exc:
            refused += 1
            category = _refusal_category(str(exc))
            histogram[category] = histogram.get(category, 0) + 1
            for span in detect_meta_tool_spans(pattern):
                meta_tool_spans += 1
                meta_tool_varying += int(span.get("varying_flows", 0))
            continue
        except Exception:  # never let a surprising pattern crash the measurement
            continue
        compiled += 1
        for step in pattern.steps:
            for binding in step.arg_bindings.values():
                if binding.split(":", 1)[0] == "flow":
                    flow_bindings += 1
    return {
        "recurring_workflows": len(patterns),
        "compile_attempted": len(attempted),
        "compiled": compiled,
        "refused": refused,
        "compile_yield": round(compiled / len(attempted), 4) if attempted else 0.0,
        "refusal_histogram": histogram,
        "flow_bindings": flow_bindings,
        "meta_tool_spans": meta_tool_spans,
        "meta_tool_varying_flows": meta_tool_varying,
    }


# --------------------------------------------------------------------------------------------------
# Cluster / group quality (Q1, the part that is NOT about compile yield).
# --------------------------------------------------------------------------------------------------


def _tool_sequence(trace: Trace) -> tuple[str, ...]:
    """The trace's tool-call sequence (the workflow shape semantic mining clusters on)."""
    return tuple(event.tool.name for event in trace.events if event.tool is not None)


def group_quality(traces: list[Trace]) -> dict[str, Any]:
    """Cohesion of one group of traces: sequence purity, distinct sequences, mean length.

    *Purity* is the fraction of the group's traces that follow its single most common tool sequence,
    a clean group is dominated by one shape (purity near 1); a heterogeneous group is not (purity low).
    """
    sequences = [_tool_sequence(trace) for trace in traces]
    counts = Counter(sequences)
    total = len(sequences)
    top_seq, top_support = counts.most_common(1)[0] if counts else ((), 0)
    lengths = [len(seq) for seq in sequences]
    return {
        "trace_count": total,
        "distinct_sequences": len(counts),
        "sequence_purity": round(top_support / total, 4) if total else 0.0,
        "top_sequence": list(top_seq)[:8],
        "top_sequence_support": top_support,
        "mean_sequence_length": round(sum(lengths) / total, 2) if total else 0.0,
    }


def flat_vs_semantic(traces: list[Trace], min_support: int = 3, min_compile_support: int = 3, label_overrides: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Q1: compare flat mining against cluster-aware (semantic) mining on the SAME traces.

    Reports, for each strategy: how many workflows are mined, the compile yield, and a weighted group
    quality (purity / distinct-sequences). Flat mining sees one group (the dataset's single
    ``workflow_hint``); semantic mining splits into intent clusters first.
    """
    flat_patterns = mine_patterns(traces, min_support=min_support)
    flat_quality = group_quality(traces)  # flat = the whole set is one workflow_hint group

    labels = label_traces(traces, label_overrides)
    clusters = group_traces_by_label(traces, labels)
    semantic = mine_semantic_workflows(traces, min_support=min_support, label_overrides=label_overrides)
    semantic_patterns = [Pattern.model_validate(item) for item in semantic["patterns"]]

    cluster_qualities = {label: group_quality(members) for label, members in clusters.items()}
    total = sum(q["trace_count"] for q in cluster_qualities.values()) or 1
    weighted_purity = round(sum(q["sequence_purity"] * q["trace_count"] for q in cluster_qualities.values()) / total, 4)

    return {
        "trace_count": len(traces),
        "min_support": min_support,
        "min_compile_support": min_compile_support,
        "flat": {
            "patterns_mined": len(flat_patterns),
            "group_count": 1,
            "weighted_sequence_purity": flat_quality["sequence_purity"],
            "distinct_sequences": flat_quality["distinct_sequences"],
            "compile_yield": compile_yield(flat_patterns, min_compile_support),
        },
        "semantic": {
            "patterns_mined": len(semantic_patterns),
            "group_count": len(clusters),
            "weighted_sequence_purity": weighted_purity,
            "distinct_sequences": sum(q["distinct_sequences"] for q in cluster_qualities.values()),
            "compile_yield": compile_yield(semantic_patterns, min_compile_support),
            "clusters": {
                label: {
                    "trace_count": q["trace_count"],
                    "patterns_mined": next((c["patterns_mined"] for c in semantic["clusters"] if c["label"] == label), 0),
                    "sequence_purity": q["sequence_purity"],
                    "distinct_sequences": q["distinct_sequences"],
                    "top_sequence": q["top_sequence"],
                }
                for label, q in sorted(cluster_qualities.items())
            },
        },
        "verdict": _q1_verdict(flat_quality["sequence_purity"], weighted_purity, len(clusters)),
    }


def _q1_verdict(flat_purity: float, semantic_purity: float, cluster_count: int) -> str:
    """One honest sentence on whether clustering-before-mining produced cleaner groups."""
    if cluster_count <= 1:
        return "All traces fell into one cluster, semantic mining reduces to flat mining on this set."
    delta = round(semantic_purity - flat_purity, 4)
    if delta > 0.02:
        return f"Clustering raised weighted sequence purity by {delta} ({flat_purity} -> {semantic_purity}) across {cluster_count} clusters: cleaner per-group workflows."
    return f"Clustering split into {cluster_count} clusters but did not materially raise sequence purity ({flat_purity} -> {semantic_purity})."


# --------------------------------------------------------------------------------------------------
# Labeler quality (Q2), heuristic vs model-supplied overrides.
# --------------------------------------------------------------------------------------------------


def labeler_agreement(traces: list[Trace], overrides: list[dict[str, Any]]) -> dict[str, Any]:
    """Q2: compare the heuristic labeler against model-supplied label overrides.

    Returns agreement on the cluster a trace lands in (after both are normalized to safe label tokens),
    label-count distributions for each, and the heuristic's confidence profile.
    """
    heuristic = label_traces(traces, label_overrides=None)
    overridden = label_traces(traces, label_overrides=overrides)
    h_by_id = {label["trace_id"]: label for label in heuristic}
    o_by_id = {label["trace_id"]: label for label in overridden}
    override_ids = {str(item.get("trace_id")) for item in overrides if item.get("trace_id")}
    compared = [tid for tid in h_by_id if tid in override_ids and tid in o_by_id]
    agree = sum(1 for tid in compared if h_by_id[tid]["label"] == o_by_id[tid]["label"])
    confidences = [float(label.get("confidence", 0.0)) for label in heuristic]
    return {
        "traces": len(traces),
        "overrides_supplied": len(override_ids),
        "compared": len(compared),
        "agreement": round(agree / len(compared), 4) if compared else None,
        "heuristic_label_summary": summarize_labels(heuristic),
        "override_label_summary": summarize_labels(overridden),
        "heuristic_mean_confidence": round(sum(confidences) / len(confidences), 4) if confidences else 0.0,
        "heuristic_low_confidence_traces": sum(1 for c in confidences if c < 0.5),
    }


def override_effect(traces: list[Trace], overrides: list[dict[str, Any]], min_support: int = 3, min_compile_support: int = 3) -> dict[str, Any]:
    """Q2: does swapping the heuristic labels for model overrides change cluster quality / yield?"""
    heuristic_run = flat_vs_semantic(traces, min_support=min_support, min_compile_support=min_compile_support, label_overrides=None)
    override_run = flat_vs_semantic(traces, min_support=min_support, min_compile_support=min_compile_support, label_overrides=overrides)
    return {
        "agreement": labeler_agreement(traces, overrides),
        "heuristic_clusters": heuristic_run["semantic"]["group_count"],
        "override_clusters": override_run["semantic"]["group_count"],
        "heuristic_weighted_purity": heuristic_run["semantic"]["weighted_sequence_purity"],
        "override_weighted_purity": override_run["semantic"]["weighted_sequence_purity"],
        "heuristic_compile_yield": heuristic_run["semantic"]["compile_yield"]["compile_yield"],
        "override_compile_yield": override_run["semantic"]["compile_yield"]["compile_yield"],
    }
