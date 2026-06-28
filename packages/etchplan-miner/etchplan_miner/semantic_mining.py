# SPDX-License-Identifier: Apache-2.0
"""Cluster-aware (semantic) mining.

Plain sequence mining groups traces by ``workflow_hint`` before looking for repeated subsequences. This
module adds a coarser grouping first: a *semantic label* (the dominant tool family plus read/write shape)
that clusters traces of the same kind of task even when their hints differ, then mines each cluster on its
own, which surfaces cleaner per-cluster workflows than mining everything together. Labels are a heuristic
by default; a caller can supply trusted ``label_overrides`` (for example from a model) keyed by trace id.
Labeling reads only redacted features (event/tool names, mutability, metadata).
"""

from __future__ import annotations

from collections import Counter, defaultdict
from typing import Any

from etchplan_core.schemas.common import Mutability
from etchplan_core.schemas.pattern import Pattern
from etchplan_core.schemas.trace import Trace

from etchplan_miner.sequence_mining import mine_patterns


def mine_semantic_workflows(traces: list[Trace], min_support: int = 2, label_overrides: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Label traces semantically, cluster by label, then mine repeated workflows inside each cluster."""
    labels = label_traces(traces, label_overrides)
    clusters = group_traces_by_label(traces, labels)
    summaries: list[dict[str, Any]] = []
    all_patterns: list[Pattern] = []
    for label, cluster_traces in sorted(clusters.items()):
        patterns = mine_patterns(cluster_traces, min_support=min_support)
        all_patterns.extend(patterns)
        summaries.append(cluster_summary(label, cluster_traces, patterns, min_support))
    return {
        "schema_version": "etchplan.semantic_cluster_mining.v1",
        "strategy": "label_then_prefix_mining",
        "min_support": min_support,
        "cluster_count": len(summaries),
        "clusters": summaries,
        "patterns": [pattern.model_dump(mode="json") for pattern in all_patterns],
    }


def cluster_summary(label: str, traces: list[Trace], patterns: list[Pattern], min_support: int) -> dict[str, Any]:
    """Build a compact summary for one semantic cluster and its top mined workflows."""
    best = highest_support_pattern(patterns)
    top = sorted(patterns, key=lambda pattern: (pattern.opportunity_score, pattern.support), reverse=True)[:3]
    return {
        "label": label,
        "trace_count": len(traces),
        "min_support": min_support,
        "patterns_mined": len(patterns),
        "read_write_counts": _read_write_counts(traces),
        "tool_sequence_consistency": _tool_sequence_consistency(traces),
        "highest_support_pattern": best.model_dump(mode="json") if best is not None else None,
        "top_patterns": [pattern.model_dump(mode="json") for pattern in top],
    }


def highest_support_pattern(patterns: list[Pattern]) -> Pattern | None:
    """Return the cluster pattern with strongest support and opportunity tie-breaks."""
    if not patterns:
        return None
    return sorted(patterns, key=lambda pattern: (pattern.support, len(pattern.steps), pattern.opportunity_score), reverse=True)[0]


def pattern_models_from_semantic_mining(mining: dict[str, Any]) -> list[Pattern]:
    """Load Pattern models from a semantic mining payload (e.g. to feed compilation)."""
    return [Pattern.model_validate(item) for item in mining.get("patterns", [])]


def label_traces(traces: list[Trace], label_overrides: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Return a semantic label record per trace, applying trusted overrides by trace id."""
    overrides = {str(label.get("trace_id")): label for label in label_overrides or [] if label.get("trace_id")}
    return [_normalize_override(trace, overrides[trace.trace_id]) if trace.trace_id in overrides else semantic_label_trace(trace) for trace in traces]


def semantic_label_trace(trace: Trace) -> dict[str, Any]:
    """Classify one trace into a semantic label (dominant tool family + read/write) from redacted features."""
    features = trace_semantic_features(trace)
    namespaces = [name.split(".")[0].split(":")[0] for name in features["tool_names"] if name]
    family = Counter(namespaces).most_common(1)[0][0] if namespaces else (features["workflow_hint"] or "unknown")
    return {
        "trace_id": trace.trace_id,
        "label": _safe_label_token(f"{family}_{features['read_write']}"),
        "confidence": 0.8 if namespaces else 0.4,
        "provenance": "heuristic",
        "read_write": features["read_write"],
        "features": features,
        "reasons": [f"dominant tool family {family!r}, {features['read_write']}"],
    }


def trace_semantic_features(trace: Trace) -> dict[str, Any]:
    """Extract redacted semantic features from event names, tool names, and metadata."""
    tool_names = [event.tool.name for event in trace.events if event.tool is not None]
    mutating = [event.tool.name for event in trace.events if event.tool is not None and event.tool.mutability != Mutability.READ_ONLY]
    return {
        "workflow_hint": trace.workflow_hint,
        "event_names": [event.name for event in trace.events][:12],
        "tool_names": tool_names[:12],
        "mutating_tool_names": mutating[:12],
        "read_write": _read_write_status(trace),
        "app_id": trace.app_id,
    }


def group_traces_by_label(traces: list[Trace], labels: list[dict[str, Any]]) -> dict[str, list[Trace]]:
    """Group trace copies by semantic label, stamping the label into a stable cluster workflow hint."""
    label_by_trace = {str(label["trace_id"]): str(label["label"]) for label in labels}
    grouped: dict[str, list[Trace]] = defaultdict(list)
    for trace in traces:
        label = label_by_trace.get(trace.trace_id, "unknown")
        metadata = {**trace.metadata, "semantic_label": label, "original_workflow_hint": trace.workflow_hint}
        grouped[label].append(trace.model_copy(update={"workflow_hint": f"semantic_{label}", "metadata": metadata}, deep=True))
    return dict(grouped)


def summarize_labels(labels: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate semantic labels into compact counts and provenance metadata."""
    return {
        "total_labeled": len(labels),
        "label_counts": dict(sorted(Counter(str(label.get("label", "unknown")) for label in labels).items())),
        "provenance_counts": dict(sorted(Counter(str(label.get("provenance", "unknown")) for label in labels).items())),
        "read_write_counts": dict(sorted(Counter(str(label.get("read_write", "unknown")) for label in labels).items())),
    }


def _read_write_status(trace: Trace) -> str:
    """Return whether a trace is read-only, mutating, or mixed/unknown."""
    tools = [event.tool for event in trace.events if event.tool is not None]
    if not tools:
        return "unknown"
    mutating = [tool for tool in tools if tool.mutability != Mutability.READ_ONLY]
    if not mutating:
        return "read_only"
    return "mutating" if len(mutating) == len(tools) else "mixed"


def _read_write_counts(traces: list[Trace]) -> dict[str, int]:
    """Count read-only versus mutating/mixed traces in a semantic cluster."""
    counts = {"read_only": 0, "mutating_or_mixed": 0}
    for trace in traces:
        mutating = any(event.compiler.is_mutating for event in trace.events)
        counts["mutating_or_mixed" if mutating else "read_only"] += 1
    return counts


def _tool_sequence_consistency(traces: list[Trace]) -> dict[str, Any]:
    """Return compact consistency of tool sequences inside a cluster (how repetitive it is)."""
    counts: dict[tuple[str, ...], int] = {}
    for trace in traces:
        sequence = tuple(event.tool.name for event in trace.events if event.tool is not None)
        counts[sequence] = counts.get(sequence, 0) + 1
    if not counts:
        return {"distinct_sequences": 0, "top_support": 0, "top_sequence": []}
    top_sequence, top_support = sorted(counts.items(), key=lambda item: item[1], reverse=True)[0]
    return {"distinct_sequences": len(counts), "top_support": top_support, "top_sequence": list(top_sequence)[:8]}


def _normalize_override(trace: Trace, override: dict[str, Any]) -> dict[str, Any]:
    """Validate a trusted (for example model-supplied) label override for one trace."""
    features = trace_semantic_features(trace)
    return {
        "trace_id": trace.trace_id,
        "label": _safe_label_token(str(override.get("label") or "unknown")),
        "confidence": float(override.get("confidence") or 0.0),
        "provenance": str(override.get("provenance") or "override"),
        "read_write": features["read_write"],
        "features": features,
        "reasons": [str(reason) for reason in override.get("reasons", [])][:5],
    }


def _safe_label_token(value: str) -> str:
    """Normalize a label token to lowercase alphanumerics and underscores."""
    normalized = "".join(character if character.isalnum() else "_" for character in value.lower()).strip("_")
    return normalized[:48] or "unknown"
