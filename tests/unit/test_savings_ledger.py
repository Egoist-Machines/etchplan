"""Per-serve savings ledger (run_savings) + the savings engine + `etch report` rendering.

Covers slices ①+②: the honest money/time math (etchplan_runtime.savings), its persistence
(Repository.record_run_savings / savings_totals), the executor wiring, and the report
renderers, plus the Codex PascalCase hook-config fix.
"""

from __future__ import annotations

import json
from pathlib import Path

from etchplan_cli.main import _load_obj, report_command
from etchplan_compiler.planner import compile_pattern
from etchplan_evals.reports import render_savings_report, savings_statusline
from etchplan_ingest.codex_hook import codex_hooks_config
from etchplan_ingest.jsonl_importer import read_jsonl
from etchplan_miner.sequence_mining import mine_patterns
from etchplan_runtime.executor import PlanExecutor
from etchplan_runtime.savings import NO_BASELINE, RECORDED_BASELINE, SHADOW_MEASURED, compute_saving
from etchplan_store.repository import Repository


def _byo():
    """Resolve the BYO example plan/registry/agent through the real CLI loader (puts cwd on sys.path)."""
    return (
        _load_obj("examples.byo.my_tools:build_plan")(),
        _load_obj("examples.byo.my_tools:build_registry")(),
        _load_obj("examples.byo.my_tools:my_agent"),
    )


# --- the savings engine: basis taxonomy + honesty ---------------------------


def test_compute_saving_recorded_baseline_never_claims_measured_money() -> None:
    """A deterministic routine vs a RECORDED baseline saves the full baseline, labeled 'recorded' (not 'measured')."""
    plan, _, _ = _byo()
    plan.metadata.baseline_provenance = "recorded"  # as if compiled from mined traces
    saving = compute_saving(plan, {"wall_ms": 5.0, "model_node_calls": 0}, served="routine")
    assert saving.served == "routine"
    assert saving.compiled_cost_usd == 0.0  # no LLM calls -> measured $0
    assert saving.cost_saved_usd == round(0.012 - 0.0, 6)
    assert saving.basis == RECORDED_BASELINE
    # The honesty rule: a realized serve never measured the agent counterfactual, so
    # the money figure is the WEAKER of (recorded baseline, measured compiled) = recorded.
    assert saving.provenance == "recorded"
    assert saving.wall_ms_saved == round(1800.0 - 5.0, 3)


def test_compute_saving_estimated_baseline_stays_estimated() -> None:
    """The BYO demo's hand-set baseline is 'estimated' and the saving is labeled honestly."""
    plan, _, _ = _byo()  # provenance defaults to "estimated"
    saving = compute_saving(plan, {"wall_ms": 5.0, "model_node_calls": 0}, served="routine")
    assert saving.basis == "estimated_baseline"
    assert saving.provenance == "estimated"
    assert saving.provenance != "measured"


def test_compute_saving_no_baseline_refuses_dollar_claim() -> None:
    """With no baseline anchor, the engine claims $0 saved with provenance 'unknown', honest silence."""
    plan, _, _ = _byo()
    plan.metadata.baseline_cost_usd = None
    plan.metadata.baseline_latency_ms = None
    saving = compute_saving(plan, {"wall_ms": 5.0, "model_node_calls": 0}, served="routine")
    assert saving.basis == NO_BASELINE
    assert saving.cost_saved_usd == 0.0
    assert saving.provenance == "unknown"


def test_compute_saving_shadow_is_measured_time_zero_realized_money() -> None:
    """Shadow is a real A/B: measured time delta, but $0 realized (the agent's answer served)."""
    plan, _, _ = _byo()
    saving = compute_saving(plan, {"wall_ms": 4.0, "model_node_calls": 0}, served="shadow", agent_wall_ms=2000.0)
    assert saving.basis == SHADOW_MEASURED
    assert saving.served == "shadow"
    assert saving.cost_saved_usd == 0.0  # not realized
    assert saving.provenance == "measured"  # the TIME number is measured
    assert saving.wall_ms_saved == round(2000.0 - 4.0, 3)


# --- persistence: ledger round-trip + totals --------------------------------


def test_record_run_savings_round_trip(tmp_path) -> None:
    """Each serve is its own ledger row; totals separate realized from shadow and aggregate per-plan."""
    repo = Repository(tmp_path / "sv.sqlite")
    try:
        plan, _, _ = _byo()
        for _ in range(3):
            repo.record_run_savings(compute_saving(plan, {"wall_ms": 5.0, "model_node_calls": 0}, served="routine", harness="claude-code"))
        repo.record_run_savings(compute_saving(plan, {"wall_ms": 4.0, "model_node_calls": 0}, served="shadow", agent_wall_ms=900.0))
        totals = repo.savings_totals()
        assert totals["routine_serves"] == 3
        assert totals["shadow_serves"] == 1
        assert totals["cost_saved_usd"] == round(0.012 * 3, 6)
        assert totals["harness_breakdown"] == {"claude-code": 3}
        assert totals["shadow_wall_ms_saved"] == round(900.0 - 4.0, 3)
        assert totals["by_plan"][0]["plan_id"] == plan.metadata.plan_id
        assert totals["by_plan"][0]["routine_serves"] == 3
    finally:
        repo.close()


# --- executor wiring (end to end) -------------------------------------------


def test_executor_records_routine_saving_and_real_wall_ms(tmp_path) -> None:
    """A successful routine serve writes one realized ledger row, and wall_ms is now real (timing fix)."""
    plan, registry, agent = _byo()
    repo = Repository(tmp_path / "e2e.sqlite")
    try:
        result = PlanExecutor(plan, registry=registry, fallback_agent=agent, repository=repo, harness="claude-code", session_id="s1").run({"city": "London"})
        assert result["status"] == "success"
        assert "wall_ms" in result["stats"]  # success path now stamps real elapsed
        totals = repo.savings_totals()
        assert totals["routine_serves"] == 1
        assert totals["cost_saved_usd"] == 0.012  # estimated baseline 0.012 - $0 compiled
        assert totals["provenance_breakdown"] == {"estimated": 1}
        assert totals["harness_breakdown"] == {"claude-code": 1}
    finally:
        repo.close()


def test_executor_shadow_records_shadow_saving_not_realized(tmp_path) -> None:
    """A shadow run records a measured-time shadow row and zero realized money/serves."""
    plan, registry, agent = _byo()
    repo = Repository(tmp_path / "shadow.sqlite")
    try:
        result = PlanExecutor(plan, registry=registry, fallback_agent=agent, shadow=True, repository=repo).run({"city": "London"})
        assert result["status"] == "shadow"
        totals = repo.savings_totals()
        assert totals["routine_serves"] == 0
        assert totals["shadow_serves"] == 1
        assert totals["cost_saved_usd"] == 0.0
    finally:
        repo.close()


def test_executor_without_repository_does_not_crash() -> None:
    """No repository bound -> no ledger writes, no error (savings recording is best-effort)."""
    plan, registry, agent = _byo()
    result = PlanExecutor(plan, registry=registry, fallback_agent=agent).run({"city": "London"})
    assert result["status"] == "success"


# --- compiler anchors the recorded baseline ---------------------------------


def test_compile_pattern_sets_recorded_baseline_anchor() -> None:
    """compile_pattern carries the pattern's measured averages as a 'recorded' baseline anchor."""
    traces = read_jsonl(Path("examples/toy_refund_agent/traces.jsonl"))
    pattern = mine_patterns(traces, min_support=5)[0]
    plan = compile_pattern(pattern)
    assert plan.metadata.baseline_provenance == "recorded"
    assert plan.metadata.baseline_cost_usd == pattern.avg_cost_usd
    assert plan.metadata.baseline_latency_ms == pattern.avg_latency_ms


# --- report renderers --------------------------------------------------------


def test_render_savings_report_all_formats(tmp_path) -> None:
    """Every report format renders the totals with the expected, honest content."""
    repo = Repository(tmp_path / "r.sqlite")
    try:
        plan, _, _ = _byo()
        repo.record_run_savings(compute_saving(plan, {"wall_ms": 5.0, "model_node_calls": 0}, served="routine", harness="claude-code"))
        totals = repo.savings_totals()
    finally:
        repo.close()
    terminal = render_savings_report(totals, "terminal")
    assert "Etchplan" in terminal and "Money saved" in terminal and "$0.01" in terminal
    assert "exact only under its basis" in terminal  # the honesty caveat is always shown
    statusline = render_savings_report(totals, "statusline")
    assert statusline.startswith("etch ⚡") and "routine" in statusline
    parsed = json.loads(render_savings_report(totals, "json"))
    assert parsed["routine_serves"] == 1
    assert "Etchplan saved" in render_savings_report(totals, "notify")
    html = render_savings_report(totals, "html")
    assert "<table" in html and "Etchplan savings" in html


def test_statusline_learning_state_when_empty(tmp_path) -> None:
    """With an empty ledger the statusline shows a learning/no-serves state, not a fake $0 win."""
    repo = Repository(tmp_path / "empty.sqlite")
    try:
        totals = repo.savings_totals()
    finally:
        repo.close()
    assert "no serves" in savings_statusline(totals)


# --- CLI command -------------------------------------------------------------


def test_report_command_cli(tmp_path, capsys) -> None:
    """`etch report` prints the statusline and writes an HTML report file."""
    db = tmp_path / "cli.sqlite"
    repo = Repository(db)
    try:
        plan, _, _ = _byo()
        repo.record_run_savings(compute_saving(plan, {"wall_ms": 5.0, "model_node_calls": 0}, served="routine"))
    finally:
        repo.close()
    report_command(db=db, format="statusline", plan_id=None, out=None, open_report=False)
    assert "etch ⚡" in capsys.readouterr().out
    target = tmp_path / "r.html"
    report_command(db=db, format="html", plan_id=None, out=target, open_report=False)
    assert target.exists() and "Etchplan savings" in target.read_text(encoding="utf-8")


# --- the Codex PascalCase fix ------------------------------------------------


def test_codex_hooks_config_uses_pascalcase(tmp_path) -> None:
    """codex_hooks_config emits current PascalCase events + matcher shape, not stale lowercase."""
    cfg = codex_hooks_config(tmp_path / "etch-codex-hook.sh")["hooks"]
    assert set(cfg) == {"PostToolUse", "SessionStart", "Stop"}
    assert cfg["PostToolUse"][0]["matcher"] == "*"
    assert cfg["PostToolUse"][0]["hooks"][0]["type"] == "command"
    assert "post_tool_use" not in cfg and "stop" not in cfg
