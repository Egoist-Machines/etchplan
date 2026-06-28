# SPDX-License-Identifier: Apache-2.0
"""Cluster-aware (semantic) mining: label traces by intent, then mine each cluster separately."""

from __future__ import annotations

from pathlib import Path

from etchplan_ingest.jsonl_importer import read_jsonl
from etchplan_miner.semantic_mining import (
    group_traces_by_label,
    label_traces,
    mine_semantic_workflows,
    semantic_label_trace,
)


def _mixed_traces():
    """Two real corpora of different tool families (weather + github), combined into one trace set."""
    weather = read_jsonl(Path("examples/real_traces/weather_brief/traces.jsonl"), source="real_api_agent")
    github = read_jsonl(Path("examples/real_traces/github_repo/traces.jsonl"), source="real_api_agent")
    return weather + github


def test_semantic_label_is_family_plus_read_write() -> None:
    """A trace's label is its dominant tool family and read/write shape."""
    weather = read_jsonl(Path("examples/real_traces/weather_brief/traces.jsonl"), source="real_api_agent")
    label = semantic_label_trace(weather[0])
    assert label["label"] == "weather_read_only"
    assert label["provenance"] == "heuristic"


def test_clustering_separates_tool_families() -> None:
    """Traces of different tool families land in different semantic clusters."""
    traces = _mixed_traces()
    clusters = group_traces_by_label(traces, label_traces(traces))
    assert set(clusters) == {"weather_read_only", "github_read_only"}
    assert all(len(members) >= 10 for members in clusters.values())


def test_mine_semantic_workflows_mines_each_cluster() -> None:
    """Cluster-aware mining yields one cluster per family, each with its own mined workflow."""
    report = mine_semantic_workflows(_mixed_traces(), min_support=3)
    assert report["cluster_count"] == 2
    by_label = {cluster["label"]: cluster for cluster in report["clusters"]}
    assert by_label["weather_read_only"]["patterns_mined"] >= 1
    assert by_label["github_read_only"]["patterns_mined"] >= 1
    # each cluster's traces share one dominant tool sequence (high consistency)
    assert by_label["weather_read_only"]["tool_sequence_consistency"]["top_support"] >= 3


def test_label_override_is_applied() -> None:
    """A trusted label override (e.g. model-supplied) replaces the heuristic label for that trace."""
    traces = _mixed_traces()
    override = [{"trace_id": traces[0].trace_id, "label": "custom intent!", "provenance": "model", "confidence": 0.9}]
    labels = {label["trace_id"]: label for label in label_traces(traces, label_overrides=override)}
    assert labels[traces[0].trace_id]["label"] == "custom_intent"  # normalized token
    assert labels[traces[0].trace_id]["provenance"] == "model"
