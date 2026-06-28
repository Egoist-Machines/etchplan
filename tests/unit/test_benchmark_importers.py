"""Tests for local benchmark smoke fixture converters."""

from __future__ import annotations

import json
from pathlib import Path

from etchplan_ingest.benchmark_importers import (
    compact_trace_sample,
    convert_mind2web_record,
    load_benchmark_fixture,
    load_modal_benchmark_report,
)


def test_all_benchmark_fixtures_normalize() -> None:
    """tau-bench, AppWorld, and WorkArena fixtures all normalize to valid traces."""
    fixtures = [
        ("tau_bench", Path("examples/benchmarks/tau_bench/fixture.json")),
        ("appworld", Path("examples/benchmarks/appworld/fixture.json")),
        ("workarena", Path("examples/benchmarks/workarena/fixture.json")),
        ("mind2web", Path("examples/benchmarks/mind2web/fixture.json")),
    ]
    for benchmark, path in fixtures:
        traces = load_benchmark_fixture(path, benchmark)
        assert len(traces) == 1
        assert traces[0].metadata["benchmark"] in {"tau_bench", "appworld", "workarena", "mind2web"}


def test_mind2web_converter_redacts_html_and_values() -> None:
    """Mind2Web conversion preserves compact action evidence without raw HTML or values."""
    record = json.loads(Path("examples/benchmarks/mind2web/fixture.json").read_text(encoding="utf-8"))[0]
    trace = convert_mind2web_record(record)
    assert trace.metadata["raw_html_committed"] is False
    assert trace.metadata["cleaned_html_committed"] is False
    assert trace.metadata["action_sequence"] == ["CLICK", "TYPE", "CLICK"]
    assert len(trace.metadata["step_history_ids"]) == 3
    assert trace.events[0].input.redacted["step_history_id"].startswith("m2w_step_")
    assert trace.events[0].input.redacted["target"]["element_fingerprint"]
    assert trace.events[0].output.redacted["candidate_metadata"]["target_element_fingerprint"]
    assert trace.events[1].input.redacted["value_type"] == "str"
    serialized = json.dumps(trace.model_dump(mode="json"))
    assert "raw_html" in serialized
    assert "cleaned_html" in serialized
    assert "Find a product" not in serialized


def test_modal_benchmark_report_loads_inline_normalized_samples(tmp_path) -> None:
    """Compact Modal reports with inline samples load into canonical traces."""
    traces = load_benchmark_fixture(Path("examples/benchmarks/appworld/fixture.json"), "appworld")
    report_path = tmp_path / "appworld_report.json"
    report_path.write_text(
        json.dumps(
            {
                "schema_version": "etchplan.benchmark_report.v1",
                "benchmark": "appworld",
                "normalized_trace_sample": compact_trace_sample(traces),
            }
        ),
        encoding="utf-8",
    )
    report, loaded = load_modal_benchmark_report(report_path)
    assert report["benchmark"] == "appworld"
    assert loaded[0].trace_id == traces[0].trace_id


def test_modal_benchmark_report_loads_jsonl_sidecar(tmp_path) -> None:
    """Compact Modal reports can reference a JSONL sidecar sample."""
    traces = load_benchmark_fixture(Path("examples/benchmarks/workarena/fixture.json"), "workarena")
    sidecar_path = tmp_path / "workarena_sample.jsonl"
    sidecar_path.write_text("\n".join(trace.model_dump_json() for trace in traces) + "\n", encoding="utf-8")
    report_path = tmp_path / "workarena_report.json"
    report_path.write_text(
        json.dumps(
            {
                "schema_version": "etchplan.benchmark_report.v1",
                "benchmark": "workarena",
                "artifacts": {"normalized_trace_sample_path": sidecar_path.name},
            }
        ),
        encoding="utf-8",
    )
    _, loaded = load_modal_benchmark_report(report_path)
    assert loaded[0].metadata["benchmark"] == "workarena"


def test_committed_modal_reports_load() -> None:
    """Committed compact Modal examples remain importable review artifacts."""
    for benchmark in ["tau_bench", "appworld", "workarena"]:
        report, traces = load_modal_benchmark_report(Path(f"examples/benchmark_reports/{benchmark}_modal_report.json"))
        assert report["traces_normalized"] == 3
        assert len(traces) == 3
        assert traces[0].metadata["benchmark"] == benchmark


def test_modal_evaluation_report_loads_without_traces(tmp_path) -> None:
    """Benchmark evaluation reports are readable even though they do not embed traces."""
    report_path = tmp_path / "tau_eval.json"
    report_path.write_text(
        json.dumps({"schema_version": "etchplan.benchmark_evaluation.v1", "benchmark": "tau_bench", "dataset_size": 25}),
        encoding="utf-8",
    )
    report, traces = load_modal_benchmark_report(report_path)
    assert report["benchmark"] == "tau_bench"
    assert traces == []


def test_modal_semantic_and_native_report_shapes_load_without_traces(tmp_path) -> None:
    """New compact semantic/oracle/efficiency report fragments remain locally readable."""
    schemas = [
        "etchplan.semantic_label_summary.v1",
        "etchplan.semantic_cluster_mining.v1",
        "etchplan.benchmark_native_oracle.v1",
        "etchplan.benchmark_efficiency.v1",
        "etchplan.benchmark_event_log.v1",
        "etchplan.tau_adapter_decision.v1",
        "etchplan.appworld_mutation_safety.v1",
        "etchplan.mind2web_offline_metrics.v1",
        "etchplan.gated_dataset_preflight.v1",
        "etchplan.benchmark_improvement_summary.v1",
    ]
    for schema in schemas:
        report_path = tmp_path / f"{schema}.json"
        report_path.write_text(json.dumps({"schema_version": schema, "benchmark": "tau_bench"}), encoding="utf-8")
        report, traces = load_modal_benchmark_report(report_path)
        assert report["schema_version"] == schema
        assert traces == []


def test_modal_run_summary_ignores_missing_remote_volume_sidecars(tmp_path) -> None:
    """Full-run summaries can reference Modal-only sidecars without breaking local reads."""
    report_path = tmp_path / "summary.json"
    report_path.write_text(
        json.dumps(
            {
                "schema_version": "etchplan.benchmark_run_summary.v1",
                "runs": {
                    "tau_bench": {
                        "schema_version": "etchplan.benchmark_report.v1",
                        "benchmark": "tau_bench",
                        "artifacts": {"normalized_trace_sample_path": "/outputs/tau_sample.jsonl"},
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    report, traces = load_modal_benchmark_report(report_path)
    assert report["schema_version"] == "etchplan.benchmark_run_summary.v1"
    assert traces == []
