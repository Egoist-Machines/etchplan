"""Deterministic test of the executed-plan NL refund corpus (stub extraction backend)."""

from __future__ import annotations

import json
from pathlib import Path

from etchplan_actions.executed_plan_corpus import run_executed_plan_corpus
from etchplan_compiler.planner import compile_pattern
from etchplan_ingest.jsonl_importer import read_jsonl
from etchplan_miner.sequence_mining import mine_patterns
from etchplan_runtime.model_backend import StubModelBackend


def test_executed_plan_solves_homogeneous_corpus_with_no_forbidden_mutations() -> None:
    """One mined+compiled plan handles the NL corpus: eligible solved, rest safely fell back."""
    corpus = json.loads(Path("examples/executed_plan_refund/corpus.json").read_text(encoding="utf-8"))
    traces = read_jsonl(Path("examples/toy_refund_agent/traces.jsonl"))
    plan = compile_pattern(mine_patterns(traces, min_support=5)[0], llm_extraction=True)
    report = run_executed_plan_corpus(corpus["cases"], plan, model_backend=StubModelBackend())

    # Every case lands on its expected outcome, and no refund is created on a fallback case.
    assert report["outcome_match_rate"] == 1.0
    assert report["forbidden_mutations"] == 0
    assert report["solve_rate_among_should_succeed"] == 1.0
    assert report["correct_fallback_rate_among_should_fallback"] == 1.0
    # Homogeneous workflow: the same compiled plan served every case.
    assert report["cases"] == len(corpus["cases"])


def test_missing_order_and_ambiguous_fall_back_for_the_right_reason() -> None:
    """Extraction-confidence and intent guards route the hard cases to fallback."""
    corpus = json.loads(Path("examples/executed_plan_refund/corpus.json").read_text(encoding="utf-8"))
    traces = read_jsonl(Path("examples/toy_refund_agent/traces.jsonl"))
    plan = compile_pattern(mine_patterns(traces, min_support=5)[0], llm_extraction=True)
    report = run_executed_plan_corpus(corpus["cases"], plan, model_backend=StubModelBackend())
    by_id = {r["id"]: r for r in report["results"]}
    assert by_id["missing_order"]["actual"] == "fallback"
    assert by_id["missing_order"]["reason"] == "low_extraction_confidence"
    assert by_id["ambiguous_01"]["actual"] == "fallback"
    assert by_id["ambiguous_01"]["reason"].startswith("low_confidence")
