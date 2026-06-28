# SPDX-License-Identifier: Apache-2.0
"""Semantic-mining experiment harness: flat-vs-semantic comparison and labeler-quality metrics.

These exercise the measurement layer (etchplan_evals.semantic_mining_experiment) on the committed real
example corpora, no Modal or network. They pin the property the roadmap asks about: clustering a mixed
set by intent before mining yields cleaner per-group workflows than mining the mixed set flat.
"""

from __future__ import annotations

from pathlib import Path

from etchplan_evals.semantic_mining_experiment import (
    compile_yield,
    flat_vs_semantic,
    group_quality,
    labeler_agreement,
    override_effect,
)
from etchplan_ingest.jsonl_importer import read_jsonl
from etchplan_miner.sequence_mining import mine_patterns


def _mixed_traces():
    """Two real corpora of different tool families (weather + github) combined into one set."""
    weather = read_jsonl(Path("examples/real_traces/weather_brief/traces.jsonl"), source="real_api_agent")
    github = read_jsonl(Path("examples/real_traces/github_repo/traces.jsonl"), source="real_api_agent")
    return weather + github


def test_group_quality_purity_is_one_for_a_single_family() -> None:
    """A single-family corpus follows one dominant sequence (purity 1.0)."""
    weather = read_jsonl(Path("examples/real_traces/weather_brief/traces.jsonl"), source="real_api_agent")
    quality = group_quality(weather)
    assert quality["sequence_purity"] == 1.0
    assert quality["distinct_sequences"] == 1


def test_clustering_raises_weighted_sequence_purity() -> None:
    """Clustering a mixed (weather+github) set by intent yields cleaner groups than flat mining."""
    traces = _mixed_traces()
    report = flat_vs_semantic(traces, min_support=3, min_compile_support=3)
    assert report["flat"]["group_count"] == 1
    assert report["semantic"]["group_count"] == 2
    # flat mining mixes two families into one group; semantic mining separates them (purity goes up)
    assert report["semantic"]["weighted_sequence_purity"] > report["flat"]["weighted_sequence_purity"]
    assert report["semantic"]["weighted_sequence_purity"] == 1.0
    assert "cleaner per-group workflows" in report["verdict"]


def test_compile_yield_matches_etch_yield_on_structured_corpora() -> None:
    """These real structured workflows compile, so both strategies report full compile yield."""
    traces = _mixed_traces()
    report = flat_vs_semantic(traces, min_support=3, min_compile_support=3)
    assert report["flat"]["compile_yield"]["compile_yield"] == 1.0
    assert report["semantic"]["compile_yield"]["compile_yield"] == 1.0
    # sanity: compile_yield() agrees with mine_patterns + the same metric run directly
    direct = compile_yield(mine_patterns(traces, min_support=3), min_compile_support=3)
    assert direct["compile_yield"] == 1.0


def test_labeler_agreement_detects_disagreeing_overrides() -> None:
    """A model override that re-labels a family is counted as disagreement with the heuristic."""
    traces = _mixed_traces()
    github_ids = [t.trace_id for t in traces if "github" in t.workflow_hint.lower()]
    overrides = [{"trace_id": tid, "label": "code_inspection", "provenance": "model", "confidence": 0.95} for tid in github_ids]
    agreement = labeler_agreement(traces, overrides)
    assert agreement["overrides_supplied"] == len(github_ids)
    assert agreement["compared"] == len(github_ids)
    assert agreement["agreement"] == 0.0  # heuristic says github_read_only, model says code_inspection
    assert agreement["heuristic_mean_confidence"] > 0.0


def test_override_effect_reports_both_runs() -> None:
    """override_effect runs semantic mining twice (heuristic vs override) and compares them."""
    traces = _mixed_traces()
    github_ids = [t.trace_id for t in traces if "github" in t.workflow_hint.lower()]
    overrides = [{"trace_id": tid, "label": "code_inspection", "provenance": "model", "confidence": 0.95} for tid in github_ids]
    effect = override_effect(traces, overrides, min_support=3, min_compile_support=3)
    assert effect["heuristic_clusters"] == 2
    assert effect["override_clusters"] == 2
    # relabeling one family to a new token keeps purity high (still two clean clusters)
    assert effect["override_weighted_purity"] == 1.0
