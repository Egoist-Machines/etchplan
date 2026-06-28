# SPDX-License-Identifier: Apache-2.0
"""Benchmark converters for local fixtures and compact Modal benchmark reports."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from etchplan_core.hashing import sha256_json
from etchplan_core.schemas.trace import Trace

from etchplan_ingest.normalizer import normalize_trace

SUPPORTED_MODAL_REPORT_SCHEMAS = {
    "etchplan.benchmark_report.v1",
    "etchplan.benchmark_evaluation.v1",
    "etchplan.benchmark_run_summary.v1",
    "etchplan.benchmark_improvement_summary.v1",
    "etchplan.semantic_label_summary.v1",
    "etchplan.semantic_cluster_mining.v1",
    "etchplan.benchmark_native_oracle.v1",
    "etchplan.benchmark_efficiency.v1",
    "etchplan.benchmark_event_log.v1",
    "etchplan.tau_adapter_decision.v1",
    "etchplan.appworld_mutation_safety.v1",
    "etchplan.mind2web_offline_metrics.v1",
    "etchplan.gated_dataset_preflight.v1",
    "etchplan.workflow_script.v1",
    "etchplan.workflow_script_replay.v1",
    "etchplan.deep_pass_summary.v1",
    "etchplan.research_guided_benchmark_evidence.v1",
}

# The report schema-version namespace was renamed ``aec.*`` -> ``etchplan.*`` alongside
# the project rename. Canonicalize on read so older/committed artifacts tagged ``aec.*``
# (e.g. the recorded reports under examples/benchmark_reports/) still import unchanged.
_LEGACY_SCHEMA_PREFIX = "aec."
_SCHEMA_PREFIX = "etchplan."


def _canonical_schema(schema_version: Any) -> Any:
    """Map a legacy ``aec.*`` schema_version onto its ``etchplan.*`` equivalent."""
    if isinstance(schema_version, str) and schema_version.startswith(_LEGACY_SCHEMA_PREFIX):
        return _SCHEMA_PREFIX + schema_version[len(_LEGACY_SCHEMA_PREFIX) :]
    return schema_version


def convert_tau_trajectory(raw: dict[str, Any]) -> Trace:
    """Convert a tau-bench style customer-service trajectory to a canonical trace."""
    return normalize_trace(_convert_common(raw, "tau_bench", "customer_service"), source="tau_bench")


def convert_appworld_task(raw: dict[str, Any]) -> Trace:
    """Convert an AppWorld API task trajectory to a canonical trace."""
    return normalize_trace(_convert_common(raw, "appworld", "api_task"), source="appworld")


def convert_workarena_task(raw: dict[str, Any]) -> Trace:
    """Convert a WorkArena/BrowserGym browser trajectory to a canonical trace."""
    return normalize_trace(_convert_common(raw, "workarena", "browser_task"), source="workarena")


def convert_mind2web_record(raw: dict[str, Any]) -> Trace:
    """Convert a redacted Mind2Web offline action record to a canonical trace."""
    return normalize_trace(_convert_common(_mind2web_raw_to_trace(raw), "mind2web", "offline_web_action"), source="mind2web")


def load_benchmark_fixture(path: Path, benchmark: str) -> list[Trace]:
    """Load a small benchmark fixture file and convert each record by benchmark family."""
    converters = {
        "tau_bench": convert_tau_trajectory,
        "appworld": convert_appworld_task,
        "workarena": convert_workarena_task,
        "mind2web": convert_mind2web_record,
    }
    converter = converters[benchmark]
    records = json.loads(path.read_text(encoding="utf-8"))
    return [converter(record) for record in records]


def load_modal_benchmark_report(path: Path) -> tuple[dict[str, Any], list[Trace]]:
    """Load a compact Modal benchmark report and return its metadata plus traces."""
    report = json.loads(path.read_text(encoding="utf-8"))
    if _canonical_schema(report.get("schema_version")) not in SUPPORTED_MODAL_REPORT_SCHEMAS:
        raise ValueError(f"unsupported benchmark report schema: {report.get('schema_version')}")
    traces = traces_from_benchmark_report(report, base_path=path.parent)
    return report, traces


def traces_from_benchmark_report(report: dict[str, Any], base_path: Path | None = None) -> list[Trace]:
    """Extract normalized trace samples from an inline or sidecar Modal report payload."""
    if _canonical_schema(report.get("schema_version")) in {
        "etchplan.benchmark_evaluation.v1",
        "etchplan.benchmark_improvement_summary.v1",
        "etchplan.semantic_label_summary.v1",
        "etchplan.semantic_cluster_mining.v1",
        "etchplan.benchmark_native_oracle.v1",
        "etchplan.benchmark_efficiency.v1",
        "etchplan.benchmark_event_log.v1",
        "etchplan.tau_adapter_decision.v1",
        "etchplan.appworld_mutation_safety.v1",
        "etchplan.mind2web_offline_metrics.v1",
        "etchplan.gated_dataset_preflight.v1",
        "etchplan.workflow_script.v1",
        "etchplan.workflow_script_replay.v1",
        "etchplan.deep_pass_summary.v1",
        "etchplan.research_guided_benchmark_evidence.v1",
    }:
        return []
    if _canonical_schema(report.get("schema_version")) == "etchplan.benchmark_run_summary.v1":
        return traces_from_run_summary(report, base_path=base_path)
    inline = report.get("normalized_trace_sample")
    if inline is not None:
        return [Trace.model_validate(item) for item in inline]
    artifact_path = report.get("artifacts", {}).get("normalized_trace_sample_path")
    if artifact_path is None:
        return []
    path = Path(artifact_path)
    if not path.is_absolute() and base_path is not None:
        path = base_path / path
    if not path.exists():
        return []
    if path.suffix == ".jsonl":
        return [Trace.model_validate_json(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    return [Trace.model_validate(item) for item in json.loads(path.read_text(encoding="utf-8"))]


def traces_from_run_summary(report: dict[str, Any], base_path: Path | None = None) -> list[Trace]:
    """Extract any embedded benchmark-report traces from a compact full-run summary."""
    traces: list[Trace] = []
    runs = report.get("runs", {})
    for value in runs.values():
        if isinstance(value, dict) and _canonical_schema(value.get("schema_version")) == "etchplan.benchmark_report.v1":
            traces.extend(traces_from_benchmark_report(value, base_path=base_path))
    return traces


def compact_trace_sample(traces: list[Trace], limit: int = 3) -> list[dict[str, Any]]:
    """Serialize a small normalized trace sample for safe reports and review fixtures."""
    return [trace.model_dump(mode="json") for trace in traces[:limit]]


def _convert_common(raw: dict[str, Any], app_id: str, workflow_hint: str) -> dict[str, Any]:
    """Map a simplified external trajectory into the raw trace shape used by normalizer."""
    return {
        "trace_id": raw["trace_id"],
        "tenant_id": raw.get("tenant_id", "tenant_benchmark"),
        "app_id": app_id,
        "workflow_hint": raw.get("workflow_hint", workflow_hint),
        "started_at": raw["started_at"],
        "ended_at": raw["ended_at"],
        "status": raw.get("status", "success"),
        "outcome": raw.get("outcome", {"label": "resolved", "score": 1.0, "human_escalated": False}),
        "events": raw.get("steps", raw.get("events", [])),
        "metadata": {"benchmark": app_id, **raw.get("metadata", {})},
    }


def _mind2web_raw_to_trace(raw: dict[str, Any]) -> dict[str, Any]:
    """Map Mind2Web fields into a raw trace while preserving only compact redacted evidence."""
    if "steps" in raw or "events" in raw:
        return raw
    started_at = datetime(2026, 6, 6, 16, 0, tzinfo=UTC)
    actions = list(raw.get("actions") or [])
    trace_id = str(raw.get("trace_id") or raw.get("annotation_id") or "mind2web_unknown")
    steps = [_mind2web_action_event(action, trace_id, index) for index, action in enumerate(actions)]
    return {
        "trace_id": f"mind2web_{trace_id}",
        "workflow_hint": "offline_web_action",
        "started_at": raw.get("started_at", started_at.isoformat()),
        "ended_at": raw.get("ended_at", (started_at + timedelta(seconds=max(len(steps), 1))).isoformat()),
        "outcome": {"label": "offline_trace", "score": 1.0, "human_escalated": False},
        "steps": steps,
        "metadata": {
            "annotation_id": raw.get("annotation_id"),
            "website": raw.get("website"),
            "domain": raw.get("domain"),
            "subdomain": raw.get("subdomain"),
            "confirmed_task_chars": len(str(raw.get("confirmed_task") or "")),
            "action_count": len(actions),
            "action_sequence": [_mind2web_operation(action) for action in actions],
            "step_history_ids": [_mind2web_step_history_id(trace_id, index, action) for index, action in enumerate(actions)],
            "raw_html_committed": False,
            "cleaned_html_committed": False,
            "live_replay_oracle": False,
            **dict(raw.get("metadata") or {}),
        },
    }


def _mind2web_action_event(action: dict[str, Any], trace_id: str, index: int) -> dict[str, Any]:
    """Build one redacted browser action event from a Mind2Web action row."""
    operation = _mind2web_operation(action)
    positive_candidates = action.get("pos_candidates") or action.get("positive_candidates") or []
    negative_candidates = action.get("neg_candidates") or action.get("negative_candidates") or []
    target = _mind2web_target_summary(positive_candidates)
    raw_html = str(action.get("raw_html") or "")
    cleaned_html = str(action.get("cleaned_html") or "")
    value = action.get("value")
    return {
        "kind": "browser_action",
        "name": f"mind2web.{operation.lower()}",
        "input": {
            "operation": operation,
            "action_index": index,
            "step_history_id": _mind2web_step_history_id(trace_id, index, action),
            "value_type": type(value).__name__ if value is not None else "none",
            "value_chars": len(str(value)) if value is not None else 0,
            "target": target,
        },
        "output": {
            "positive_candidate_count": len(positive_candidates),
            "negative_candidate_count": len(negative_candidates),
            "candidate_metadata": _mind2web_candidate_metadata(positive_candidates, negative_candidates),
            "raw_html_chars": len(raw_html),
            "cleaned_html_chars": len(cleaned_html),
            "raw_html_present": bool(raw_html),
            "cleaned_html_present": bool(cleaned_html),
        },
        "cost": {"latency_ms": 250},
        "tool": {
            "name": f"mind2web.{operation.lower()}",
            "namespace": "mind2web",
            "mutability": "external_side_effect" if operation in {"CLICK", "TYPE", "SELECT"} else "read_only",
            "idempotency_supported": True,
            "dry_run_supported": False,
        },
        "metadata": {
            "trace_id": trace_id,
            "step_history_id": _mind2web_step_history_id(trace_id, index, action),
            "element_fingerprint": target.get("element_fingerprint"),
            "raw_html_redacted": True,
            "cleaned_html_redacted": True,
        },
    }


def _mind2web_operation(action: dict[str, Any]) -> str:
    """Return a normalized Mind2Web operation label from the available action keys."""
    operation = action.get("operation") or action.get("op") or action.get("action_type")
    if isinstance(operation, dict):
        operation = operation.get("op") or operation.get("type")
    return str(operation or "UNKNOWN").upper()


def _mind2web_target_summary(candidates: list[Any]) -> dict[str, Any]:
    """Summarize a positive target candidate without storing HTML or DOM text."""
    if not candidates:
        return {"available": False, "element_fingerprint": None}
    candidate = candidates[0] if isinstance(candidates[0], dict) else {}
    attributes = candidate.get("attributes") if isinstance(candidate.get("attributes"), dict) else {}
    summary = {
        "available": True,
        "tag": str(candidate.get("tag") or attributes.get("tag") or candidate.get("tag_name") or "unknown")[:40],
        "type": str(attributes.get("type") or candidate.get("type") or "unknown")[:40],
        "role": str(attributes.get("role") or candidate.get("role") or "unknown")[:40],
    }
    summary["element_fingerprint"] = sha256_json(summary)[:16]
    return summary


def _mind2web_candidate_metadata(positive_candidates: list[Any], negative_candidates: list[Any]) -> dict[str, Any]:
    """Return compact candidate counts and first-target fingerprint evidence."""
    target = _mind2web_target_summary(positive_candidates)
    return {
        "positive_count": len(positive_candidates),
        "negative_count": len(negative_candidates),
        "target_available": bool(target.get("available")),
        "target_element_fingerprint": target.get("element_fingerprint"),
    }


def _mind2web_step_history_id(trace_id: str, index: int, action: dict[str, Any]) -> str:
    """Return a stable redacted step-history id for one Mind2Web action."""
    payload = {
        "trace_id": trace_id,
        "action_index": index,
        "operation": _mind2web_operation(action),
        "value_type": type(action.get("value")).__name__ if action.get("value") is not None else "none",
    }
    return f"m2w_step_{sha256_json(payload)[:16]}"
