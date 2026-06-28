# SPDX-License-Identifier: Apache-2.0
"""First-run UX: `etch demo`, compile auto-selection of a compilable pattern, and `etch doctor`."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from etchplan_actions.demo import demo_input, demo_traces
from etchplan_cli.main import (
    _ago,
    _capture_file_status,
    _compute_yield,
    _hook_wired,
    _list_patterns,
    _refusal_category,
    _render_doctor,
    _render_yield,
    _select_compilable,
    _yield_takeaway,
    compile_pattern_command,
    demo_command,
    import_jsonl,
    mine_patterns_command,
)
from etchplan_compiler.planner import PlanSynthesisError, compile_pattern
from etchplan_compiler.serializer import read_plan

# --- bundled demo data --------------------------------------------------------


def test_demo_loaders_return_bundled_fixtures() -> None:
    """The toy fixtures ship inside the package so `etch demo` works when pip-installed."""
    traces = demo_traces()
    assert len(traces) == 20
    assert all(record.get("workflow_hint") == "support_refund" for record in traces)
    assert "user_message" in demo_input()


def test_demo_runs_end_to_end(capsys: pytest.CaptureFixture[str]) -> None:
    """`etch demo` runs import -> mine -> compile -> validate -> run and reports a successful run."""
    demo_command(keep=False)
    out = capsys.readouterr().out
    assert "imported 20 toy refund traces" in out
    assert "compiled guarded routine" in out
    assert "status=success" in out
    assert "docs/results.md" in out  # honest benchmark pointer, not a fabricated toy claim


def test_demo_writes_nothing_to_cwd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The demo uses a throwaway temp dir, it must not clutter the working directory."""
    monkeypatch.chdir(tmp_path)
    demo_command(keep=False)
    assert list(tmp_path.iterdir()) == []


# --- compile auto-selection ---------------------------------------------------


def _seed_patterns(tmp_path: Path) -> tuple[Path, Path]:
    """Import the toy traces and mine patterns into a temp DB; return (db, patterns.json)."""
    traces_path = tmp_path / "traces.jsonl"
    traces_path.write_text("\n".join(json.dumps(r, sort_keys=True) for r in demo_traces()) + "\n", encoding="utf-8")
    db = tmp_path / "db.sqlite"
    import_jsonl(traces_path, db)
    patterns_json = tmp_path / "patterns.json"
    mine_patterns_command(db, patterns_json, min_support=5)
    return db, patterns_json


def test_select_compilable_skips_unbindable_highest_support(tmp_path: Path) -> None:
    """Auto-selection picks the highest-support pattern that compiles, not the highest overall."""
    _, patterns_json = _seed_patterns(tmp_path)
    patterns, _ = _list_patterns(patterns_json, tmp_path / "db.sqlite")
    top_by_support = max(patterns, key=lambda p: p.support)
    # The highest-support pattern has free-text args and is NOT compilable...
    with pytest.raises(PlanSynthesisError):
        compile_pattern(top_by_support)
    # ...but auto-selection still finds a compilable one (lower support).
    chosen = _select_compilable(sorted(patterns, key=lambda p: p.support, reverse=True))
    assert chosen is not None
    assert chosen.pattern_id != top_by_support.pattern_id
    compile_pattern(chosen)  # does not raise


def test_compile_auto_selects_without_pattern_id(tmp_path: Path) -> None:
    """`etch compile pattern` with no --pattern-id writes a valid plan (no hand-copied hash needed)."""
    db, patterns_json = _seed_patterns(tmp_path)
    out = tmp_path / "plan.yaml"
    compile_pattern_command(patterns_path=patterns_json, pattern_id=None, out=out, db=db)
    plan = read_plan(out)
    assert plan.apiVersion == "etchplan/v1alpha1"
    # And it also works reading patterns straight from the DB (no positional path).
    out2 = tmp_path / "plan2.yaml"
    compile_pattern_command(patterns_path=None, pattern_id="top", out=out2, db=db)
    assert read_plan(out2).metadata.plan_id


# --- doctor -------------------------------------------------------------------


def test_capture_file_status_counts_events_and_last_ts(tmp_path: Path) -> None:
    """Capture status reports event count and the last timestamp, accepting the legacy aec_ts key."""
    path = tmp_path / "hook_events.jsonl"
    path.write_text(
        json.dumps({"etchplan_ts": "2026-06-20T10:00:00+00:00"}) + "\n"
        + json.dumps({"aec_ts": "2026-06-20T10:05:00+00:00"}) + "\n",
        encoding="utf-8",
    )
    status = _capture_file_status(path)
    assert status == {"exists": True, "events": 2, "last_ts": "2026-06-20T10:05:00+00:00"}
    assert _capture_file_status(tmp_path / "missing.jsonl") == {"exists": False, "events": 0, "last_ts": None}


def test_ago_renders_relative_age() -> None:
    """A recent timestamp renders as a short relative age."""
    recent = (datetime.now(UTC) - timedelta(minutes=2)).isoformat()
    assert _ago(recent).endswith("ago")
    assert _ago(None) == "unknown time"


def test_doctor_detects_claude_hook(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """doctor reports the Claude Code hook as wired only once it's in settings.json."""
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    assert _hook_wired("claude-code")[0] is False
    settings = tmp_path / ".claude" / "settings.json"
    settings.parent.mkdir(parents=True)
    hook_cmd = str(tmp_path / ".etchplan" / "etch-claude-hook.sh")
    settings.write_text(json.dumps({"hooks": {"PostToolUse": [{"matcher": "*", "hooks": [{"type": "command", "command": hook_cmd}]}]}}), encoding="utf-8")
    wired, detail = _hook_wired("claude-code")
    assert wired is True
    assert "settings.json" in detail


def test_doctor_detects_opencode_plugin_in_either_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """doctor finds the opencode plugin whether the dir is `plugin` or `plugins` (the version footgun)."""
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    assert _hook_wired("opencode")[0] is False
    plugins_dir = tmp_path / ".config" / "opencode" / "plugins"  # the 's' variant
    plugins_dir.mkdir(parents=True)
    (plugins_dir / "etchplan.ts").write_text("// plugin", encoding="utf-8")
    assert _hook_wired("opencode")[0] is True


def test_render_doctor_flags_codex_trust_footgun() -> None:
    """The rendered checklist surfaces the Codex untrusted-hook hint when codex isn't capturing."""
    report = {
        "etch_on_path": "/usr/bin/etch",
        "live_db": {"path": "/x/etch.sqlite", "exists": False, "traces": None},
        "harnesses": {
            "codex": {"hook_wired": False, "hook_detail": "not found", "capture_path": "/x/c.jsonl",
                      "capture": {"exists": False, "events": 0, "last_ts": None},
                      "hint": "Codex won't run an Untrusted hook, trust it via `codex` → /hooks (or pass --dangerously-bypass-hook-trust for headless)."},
        },
    }
    rendered = _render_doctor(report)
    assert "Etchplan doctor" in rendered
    assert "Untrusted hook" in rendered
    assert "etch setup codex --write" in rendered


# --- compile yield -----------------------------------------------------------


def test_refusal_category_buckets_known_messages() -> None:
    """Compile-refusal messages bucket into reportable reasons (the diagnostic value of `etch yield`)."""
    assert _refusal_category("pattern has unbindable arguments: ['step1.message']") == "unbindable_arguments"
    assert _refusal_category("mutating node x must include idempotency_key") == "mutating_without_idempotency"
    assert _refusal_category("mutating plans must include a mutation_gate node") == "missing_mutation_gate"
    assert _refusal_category("pattern contains no executable tool steps") == "no_tool_calls"
    assert _refusal_category("step 2 (foo) argument 'x' has no binding") == "unresolved_binding"
    assert _refusal_category("something unexpected") == "other"


def test_compute_yield_on_structured_workload(tmp_path: Path) -> None:
    """On the structured demo workload, at least one recurring workflow compiles and yield is in (0,1]."""
    _, patterns_json = _seed_patterns(tmp_path)
    patterns, _ = _list_patterns(patterns_json, tmp_path / "db.sqlite")
    report = _compute_yield(patterns, min_compile_support=3)
    assert report["compile_attempted"] >= 1
    assert report["compiled"] >= 1  # the structured refund workflow compiles
    assert 0.0 < report["compile_yield"] <= 1.0
    # the higher-support free-text variants refuse as unbindable (coding-churn signature)
    assert report["refusal_histogram"].get("unbindable_arguments", 0) >= 1
    # the compiled refund routine sources args from prior tool OUTPUTS (generalizes, not hard-codes)
    assert report["flow_bindings"] >= 1
    assert report["binding_sources"].get("flow", 0) == report["flow_bindings"]


def test_yield_render_flags_zero_data_flow_bindings() -> None:
    """A compiled routine with no flow bindings trips the hard-coding warning; one with flow does not."""
    base = {
        "traces_evaluated": 10, "recurring_workflows": 2, "compile_attempted": 2, "compiled": 1,
        "compile_yield": 0.5, "refusal_histogram": {}, "min_support": 2, "min_compile_support": 3,
        "compiled_workflows": [{"workflow_hint": "w", "support": 5}], "refused_workflows": [],
        "binding_sources": {"const": 4, "ambient": 2}, "flow_bindings": 0,
    }
    assert "0 data-flow bindings" in _render_yield(base)
    healthy = {**base, "binding_sources": {"flow": 3, "const": 1}, "flow_bindings": 3}
    assert "0 data-flow bindings" not in _render_yield(healthy)


def test_yield_takeaway_is_honest_per_case() -> None:
    """The one-line takeaway distinguishes coding churn, nothing-recurred, and a real compile."""
    coding = {"compile_attempted": 74, "compiled": 0, "refusal_histogram": {"unbindable_arguments": 74}}
    assert "free-text" in _yield_takeaway(coding)
    nothing = {"compile_attempted": 0, "compiled": 0, "refusal_histogram": {}}
    assert "recur" in _yield_takeaway(nothing)
    good = {"compile_attempted": 3, "compiled": 1, "refusal_histogram": {"unbindable_arguments": 2}}
    assert "shadow" in _yield_takeaway(good)
