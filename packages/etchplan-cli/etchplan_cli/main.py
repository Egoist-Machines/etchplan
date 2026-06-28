# SPDX-License-Identifier: Apache-2.0
"""Command-line interface for Etchplan workflows."""

from __future__ import annotations

import json
from datetime import UTC
from pathlib import Path
from typing import Annotated, Any

import typer
from etchplan_actions.replay_harness import RefundReplayHarness
from etchplan_actions.sandbox_refund import SandboxRefundTools, load_default_state
from etchplan_compiler.browser_plan import compile_browser_routine_to_plan
from etchplan_compiler.candidates import rank_candidates_by_replay, ranking_summary, synthesize_candidate_plans
from etchplan_compiler.desktop_plan import compile_desktop_routine_to_plan
from etchplan_compiler.meta_tools import compile_meta_tool, detect_meta_tool_spans
from etchplan_compiler.per_task_jit import (
    JitCache,
    ToolCatalog,
    ToolCatalogEntry,
    execute_per_task_cached,
)
from etchplan_compiler.planner import PlanSynthesisError, compile_pattern
from etchplan_compiler.serializer import read_plan, write_plan_json, write_plan_yaml
from etchplan_core.paths import hook_events_path, jit_cache_dir, meta_tools_dir, state_dir
from etchplan_core.schemas.pattern import Pattern
from etchplan_core.schemas.plan import ExecutionPlan
from etchplan_evals.reports import REPORT_FORMATS, render_savings_report, savings_notification, savings_summary
from etchplan_evals.semantic_mining_experiment import flat_vs_semantic, override_effect
from etchplan_ingest.agent_capture import convert_agent_computer_use
from etchplan_ingest.benchmark_importers import load_benchmark_fixture, load_modal_benchmark_report
from etchplan_ingest.claude_code_hook import HOOK_SCRIPT, convert_claude_code_hook_events, hook_settings_snippet
from etchplan_ingest.codex_hook import CODEX_HOOK_SCRIPT, codex_hooks_config, convert_codex_hook_events
from etchplan_ingest.desktop_capture import convert_desktop_capture_events
from etchplan_ingest.jsonl_importer import read_jsonl
from etchplan_ingest.opencode_hook import OPENCODE_PLUGIN_TS, convert_opencode_events
from etchplan_ingest.setup_assets import (
    claude_sessionend_script,
    claude_setup_settings,
    codex_setup_config,
    codex_stop_script,
    mcp_json_config,
    mcp_server_command,
    mcp_toml_block,
    opencode_setup_plugin,
    serve_hook_script,
    statusline_script,
)
from etchplan_ingest.sharing import redact_file
from etchplan_miner.sequence_mining import mine_patterns
from etchplan_runtime.executor import PlanExecutor, write_audit_jsonl
from etchplan_runtime.savings import compute_saving
from etchplan_store.repository import Repository
from etchplan_validator.executed_replay import validate_plan_by_execution
from etchplan_validator.replay import validate_plan

app = typer.Typer(help="Etchplan, compile agent workflows into efficient, safe, auditable execution plans.")
import_app = typer.Typer(help="Import traces and benchmark fixtures.")
traces_app = typer.Typer(help="Inspect normalized traces.")
mine_app = typer.Typer(help="Mine repeated workflows.")
patterns_app = typer.Typer(help="Inspect mined patterns.")
compile_app = typer.Typer(help="Compile patterns into ExecutionPlan IR.")
validate_app = typer.Typer(help="Validate ExecutionPlan IR by replay.")
hook_app = typer.Typer(help="Capture traces from a supported agent harness (Claude Code, Codex, opencode).")
plans_app = typer.Typer(help="Inspect compiled plans and their runtime statistics.")
jit_app = typer.Typer(help="Per-task JIT: generate a plan per task, validate against a tool catalog, run with fallback.")
serve_app = typer.Typer(help="Serve Etchplan in front of agents (MCP proxy for transparent substitution).")
desktop_app = typer.Typer(help="macOS computer-use preview: compile/validate/run desktop routines as guarded AppleScript.")
browser_app = typer.Typer(help="Agent web computer-use preview: compile/replay browser routines on the trust loop.")
mcp_app = typer.Typer(help="Register the etchplan-mcp server with an agent (Claude Code/Desktop, Cursor, Codex).")
app.add_typer(import_app, name="import")
app.add_typer(traces_app, name="traces")
app.add_typer(mine_app, name="mine")
app.add_typer(patterns_app, name="patterns")
app.add_typer(compile_app, name="compile")
app.add_typer(validate_app, name="validate")
app.add_typer(hook_app, name="hook")
app.add_typer(plans_app, name="plans")
app.add_typer(jit_app, name="jit")
app.add_typer(serve_app, name="serve")
app.add_typer(desktop_app, name="desktop")
app.add_typer(browser_app, name="browser")
app.add_typer(mcp_app, name="mcp")


def open_repo(db: Path) -> Repository:
    """Open the configured SQLite repository for a CLI command."""
    return Repository(db)


# Canonical live-loop database: the statusline, `etch report`, `etch ingest`, and the hook-driven
# `etch serve` all read/write this one DB under ~/.etchplan so a one-time setup accumulates savings
# in a single place. The lower-level pipeline commands keep their project-local default.
STATE_DB = state_dir() / "etch.sqlite"


def _capture_sources() -> dict[str, Any]:
    """Return per-harness (captured-events converter, default JSONL path) bindings for ingestion."""
    return {
        "claude-code": (convert_claude_code_hook_events, hook_events_path()),
        "codex": (convert_codex_hook_events, state_dir() / "hook_events_codex.jsonl"),
        "opencode": (convert_opencode_events, state_dir() / "hook_events_opencode.jsonl"),
    }


@import_app.command("jsonl")
def import_jsonl(
    path: Annotated[Path, typer.Argument(help="JSONL file containing one raw trace per line.")],
    db: Annotated[Path, typer.Option(help="SQLite database path.")] = Path(".etchplan.sqlite"),
) -> None:
    """Import normalized traces from a JSONL file into SQLite."""
    traces = read_jsonl(path)
    repo = open_repo(db)
    try:
        for trace in traces:
            repo.upsert_trace(trace)
    finally:
        repo.close()
    typer.echo(f"imported {len(traces)} traces")


@import_app.command("benchmark-fixture")
def import_benchmark_fixture(
    path: Annotated[Path, typer.Argument(help="JSON fixture containing benchmark records.")],
    benchmark: Annotated[str, typer.Option(help="One of tau_bench, appworld, workarena.")],
    db: Annotated[Path, typer.Option(help="SQLite database path.")] = Path(".etchplan.sqlite"),
) -> None:
    """Import a small benchmark smoke fixture into SQLite."""
    traces = load_benchmark_fixture(path, benchmark)
    repo = open_repo(db)
    try:
        for trace in traces:
            repo.upsert_trace(trace)
    finally:
        repo.close()
    typer.echo(f"imported {len(traces)} {benchmark} traces")


@import_app.command("benchmark-report")
def import_benchmark_report(
    path: Annotated[Path, typer.Argument(help="Compact JSON report emitted by a Modal benchmark job.")],
    db: Annotated[Path, typer.Option(help="SQLite database path.")] = Path(".etchplan.sqlite"),
) -> None:
    """Import normalized trace samples embedded in a compact Modal benchmark report."""
    report, traces = load_modal_benchmark_report(path)
    repo = open_repo(db)
    try:
        for trace in traces:
            repo.upsert_trace(trace)
    finally:
        repo.close()
    benchmark = report.get("benchmark", report.get("schema_version", "benchmark"))
    typer.echo(f"imported {len(traces)} {benchmark} traces from benchmark report")


@import_app.command("claude-hooks")
def import_claude_hooks(
    path: Annotated[Path | None, typer.Argument(help="Hook events JSONL (default: ~/.etchplan/hook_events.jsonl, falling back to legacy ~/.aec).")] = None,
    db: Annotated[Path, typer.Option(help="SQLite database path.")] = Path(".etchplan.sqlite"),
    capture_outputs: Annotated[bool, typer.Option("--capture-outputs/--no-capture-outputs", help="Record redactable structured tool OUTPUTS (field paths + 200-char-truncated, redacted values) so cross-step data-flow bindings can be learned. Default ON; --no-capture-outputs stores only a length+hash (no output content).")] = True,
) -> None:
    """Convert captured Claude Code sessions into normalized traces and import them."""
    traces = convert_claude_code_hook_events(path or hook_events_path(), capture_output_shape=capture_outputs)
    repo = open_repo(db)
    try:
        for trace in traces:
            repo.upsert_trace(trace)
    finally:
        repo.close()
    typer.echo(f"imported {len(traces)} Claude Code session traces")


@import_app.command("codex-hooks")
def import_codex_hooks(
    path: Annotated[Path | None, typer.Argument(help="Codex hook events JSONL (default ~/.etchplan/hook_events_codex.jsonl).")] = None,
    db: Annotated[Path, typer.Option(help="SQLite database path.")] = Path(".etchplan.sqlite"),
    capture_outputs: Annotated[bool, typer.Option("--capture-outputs/--no-capture-outputs", help="Record redactable structured tool OUTPUTS (field paths + 200-char-truncated, redacted values) so cross-step data-flow bindings can be learned. Default ON; --no-capture-outputs stores only a length+hash (no output content).")] = True,
) -> None:
    """Convert captured Codex sessions into normalized traces and import them."""
    traces = convert_codex_hook_events(path or (state_dir() / "hook_events_codex.jsonl"), capture_output_shape=capture_outputs)
    repo = open_repo(db)
    try:
        for trace in traces:
            repo.upsert_trace(trace)
    finally:
        repo.close()
    typer.echo(f"imported {len(traces)} Codex session traces")


@import_app.command("opencode")
def import_opencode(
    path: Annotated[Path | None, typer.Argument(help="opencode plugin events JSONL (default ~/.etchplan/hook_events_opencode.jsonl).")] = None,
    db: Annotated[Path, typer.Option(help="SQLite database path.")] = Path(".etchplan.sqlite"),
    capture_outputs: Annotated[bool, typer.Option("--capture-outputs/--no-capture-outputs", help="Record redactable structured tool OUTPUTS (field paths + 200-char-truncated, redacted values) so cross-step data-flow bindings can be learned. Default ON; --no-capture-outputs stores only a length+hash (no output content).")] = True,
) -> None:
    """Convert captured opencode sessions into normalized traces and import them."""
    traces = convert_opencode_events(path or (state_dir() / "hook_events_opencode.jsonl"), capture_output_shape=capture_outputs)
    repo = open_repo(db)
    try:
        for trace in traces:
            repo.upsert_trace(trace)
    finally:
        repo.close()
    typer.echo(f"imported {len(traces)} opencode session traces")


@import_app.command("hf-agent-traces")
def import_hf_agent_traces(
    path: Annotated[Path, typer.Argument(help="A public HuggingFace agent-trace dataset as JSONL (one row per line) or a JSON array of rows.")],
    style: Annotated[str, typer.Option(help="Dataset shape: swe-agent (trajectory of {role,text}) | sharegpt (conversations of {role,content}).")] = "swe-agent",
    db: Annotated[Path, typer.Option(help="SQLite database path.")] = Path(".etchplan.sqlite"),
) -> None:
    """Import a public HuggingFace agent-trajectory dataset (SWE-agent or ShareGPT/terminal-bench) as traces.

    Reads dataset rows from a local JSONL/JSON file (download the dataset first), converts each
    trajectory into a normalized trace of tool-name actions (args/outputs dropped, redacted + slotted),
    and imports them so they can be mined like any other capture."""
    from etchplan_ingest.hf_agent_traces import convert_sharegpt_rows, convert_swe_agent_rows

    text = path.read_text(encoding="utf-8").strip()
    if text.startswith("["):
        rows = json.loads(text)
    else:
        rows = [json.loads(line) for line in text.splitlines() if line.strip()]
    converters = {"swe-agent": convert_swe_agent_rows, "sharegpt": convert_sharegpt_rows}
    if style not in converters:
        raise typer.BadParameter("style must be one of: swe-agent, sharegpt")
    traces = converters[style](rows)
    repo = open_repo(db)
    try:
        for trace in traces:
            repo.upsert_trace(trace)
    finally:
        repo.close()
    typer.echo(f"imported {len(traces)} traces from {len(rows)} {style} rows")


@import_app.command("desktop-capture")
def import_desktop_capture(
    path: Annotated[Path, typer.Argument(help="Raw desktop-capture JSONL recorded by `etch desktop capture` (one observation per line).")],
    db: Annotated[Path, typer.Option(help="SQLite database path.")] = Path(".etchplan.sqlite"),
) -> None:
    """Convert recorded macOS GUI sessions into normalized desktop_action traces and import them.

    Each session lowers to a desktop-IR routine bound to app/menu/accessibility-element NAMES (never
    pixels), with typed text redacted and slotted, so recordings mine like any other capture. Mine the
    result with `etch mine patterns`, then turn a routine into a trust-loop plan with
    `etch desktop compile-plan`."""
    traces = convert_desktop_capture_events(path)
    repo = open_repo(db)
    try:
        for trace in traces:
            repo.upsert_trace(trace)
    finally:
        repo.close()
    typer.echo(f"imported {len(traces)} desktop-capture session traces")


@import_app.command("agent-computer-use")
def import_agent_computer_use(
    path: Annotated[Path, typer.Argument(help="JSON log of an agent's computer-use tool calls (array of {tool/action, input, session_id?}).")],
    adapter: Annotated[str, typer.Option(help="Tool family: claude-in-chrome (semantic browser actions -> browser_action) | computer-tool (coordinate computer tool -> desktop_action).")] = "claude-in-chrome",
    app: Annotated[str | None, typer.Option(help="computer-tool only: the macOS app being controlled, when the log does not carry it per call.")] = None,
    db: Annotated[Path, typer.Option(help="SQLite database path.")] = Path(".etchplan.sqlite"),
) -> None:
    """Convert an AGENT's computer-use tool-call log into traces and import them (the product path).

    An agent issues semantic actions, so capture is a hook on its tool calls (not an event tap). Semantic
    browser calls (claude-in-chrome) need no element grounding and have zero pixel fallback; the
    coordinate computer-tool degrades ungrounded clicks to a flagged pixel_click. Mine the result with
    `etch mine patterns`; desktop traces compile with `etch desktop compile-plan`."""
    key = {"claude-in-chrome": "claude_in_chrome", "computer-tool": "computer_tool"}.get(adapter)
    if key is None:
        raise typer.BadParameter("adapter must be one of: claude-in-chrome, computer-tool")
    calls = json.loads(path.read_text(encoding="utf-8"))
    traces = convert_agent_computer_use(calls, adapter=key, app=app)
    repo = open_repo(db)
    try:
        for trace in traces:
            repo.upsert_trace(trace)
    finally:
        repo.close()
    typer.echo(f"imported {len(traces)} agent computer-use traces ({adapter})")


@hook_app.command("install")
def hook_install(
    harness: Annotated[str, typer.Argument(help="Agent harness: claude-code | codex | opencode.")] = "claude-code",
    write: Annotated[bool, typer.Option(help="(claude-code only) Merge the hook config into ~/.claude/settings.json (a backup is written first).")] = False,
) -> None:
    """Install the trace-capture hook (claude-code/codex) or plugin (opencode) and show the setup snippet."""
    if harness == "codex":
        script_path = state_dir(create=True) / "etch-codex-hook.sh"
        script_path.write_text(CODEX_HOOK_SCRIPT, encoding="utf-8")
        script_path.chmod(0o755)
        typer.echo(f"wrote Codex capture script to {script_path}")
        typer.echo("add to $CODEX_HOME/hooks.json or a [hooks] table in config.toml (PascalCase events; PostToolUse skips some tool classes, see https://developers.openai.com/codex/hooks):")
        typer.echo(json.dumps(codex_hooks_config(script_path), indent=2, sort_keys=True))
        typer.echo("then import with: etch import codex-hooks")
        return
    if harness == "opencode":
        plugin_path = state_dir(create=True) / "etchplan-opencode-plugin.ts"
        plugin_path.write_text(OPENCODE_PLUGIN_TS, encoding="utf-8")
        typer.echo(f"wrote opencode plugin to {plugin_path}")
        typer.echo("copy it into your opencode plugin dir (e.g. ~/.config/opencode/plugin/), then import with: etch import opencode")
        return
    if harness != "claude-code":
        raise typer.BadParameter("harness must be one of: claude-code, codex, opencode")
    script_path = state_dir(create=True) / "etch-claude-hook.sh"
    script_path.write_text(HOOK_SCRIPT, encoding="utf-8")
    script_path.chmod(0o755)
    snippet = hook_settings_snippet(script_path)
    typer.echo(f"wrote capture script to {script_path}")
    if not write:
        typer.echo("add this to ~/.claude/settings.json (or rerun with --write):")
        typer.echo(json.dumps(snippet, indent=2, sort_keys=True))
        return
    settings_path = Path.home() / ".claude" / "settings.json"
    settings = json.loads(settings_path.read_text(encoding="utf-8")) if settings_path.exists() else {}
    backup = settings_path.with_suffix(".json.etchplan-backup")
    if settings_path.exists():
        backup.write_text(settings_path.read_text(encoding="utf-8"), encoding="utf-8")
    hooks = settings.setdefault("hooks", {})
    for event_name, entries in snippet["hooks"].items():
        existing = hooks.setdefault(event_name, [])
        for entry in entries:
            if entry not in existing:
                existing.append(entry)
    settings_path.parent.mkdir(exist_ok=True)
    settings_path.write_text(json.dumps(settings, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    typer.echo(f"merged hook config into {settings_path} (backup: {backup if backup.exists() else 'none'})")
    typer.echo(f"events will accumulate in {state_dir() / 'hook_events.jsonl'}; import with: etch import claude-hooks")


@app.command("redact")
def redact_command(
    input_path: Annotated[Path, typer.Argument(help="Trace/plan JSON or hook-events JSONL to redact for sharing.")],
    out: Annotated[Path | None, typer.Option(help="Output path (default: <input>.redacted.<ext>).")] = None,
    jsonl: Annotated[bool | None, typer.Option(help="Force JSONL (one object per line) vs a single JSON document; default inferred from the file extension.")] = None,
) -> None:
    """Redact secrets/PII and slot identifiers in a trace/plan/hook-events file so it is safe to share.

    Etchplan is local-first: nothing is uploaded. Use this before sharing a repro, attaching a
    trace to an issue, or moving captured data off the machine.
    """
    out_path = out or input_path.with_name(input_path.stem + ".redacted" + input_path.suffix)
    stats = redact_file(input_path, out_path, jsonl=jsonl)
    typer.echo(f"redacted {stats['records']} record(s) ({stats['format']}), {stats['slots']} identifier slot(s) -> {stats['out']}")


@traces_app.command("list")
def traces_list(db: Annotated[Path, typer.Option(help="SQLite database path.")] = Path(".etchplan.sqlite")) -> None:
    """List stored traces with compact workflow and cost information."""
    repo = open_repo(db)
    try:
        rows = [
            {
                "trace_id": trace.trace_id,
                "workflow_hint": trace.workflow_hint,
                "status": trace.status.value,
                "events": len(trace.events),
                "cost_usd": trace.cost.usd,
                "latency_ms": trace.cost.latency_ms,
            }
            for trace in repo.list_traces()
        ]
    finally:
        repo.close()
    typer.echo(json.dumps(rows, indent=2))


@traces_app.command("show")
def traces_show(
    trace_id: Annotated[str, typer.Argument(help="Trace identifier to inspect.")],
    db: Annotated[Path, typer.Option(help="SQLite database path.")] = Path(".etchplan.sqlite"),
) -> None:
    """Show one stored trace and its event sequence."""
    repo = open_repo(db)
    try:
        trace = repo.get_trace(trace_id)
    finally:
        repo.close()
    payload = trace.model_dump(mode="json")
    typer.echo(json.dumps(payload, indent=2, sort_keys=True))


@mine_app.command("patterns")
def mine_patterns_command(
    db: Annotated[Path, typer.Option(help="SQLite database path.")] = Path(".etchplan.sqlite"),
    out: Annotated[Path | None, typer.Option(help="Optional JSON file for mined patterns.")] = None,
    min_support: Annotated[int, typer.Option(help="Minimum prefix support.")] = 2,
) -> None:
    """Mine repeated workflow patterns from persisted traces."""
    repo = open_repo(db)
    try:
        patterns = mine_patterns(repo.list_traces(), min_support=min_support)
        for pattern in patterns:
            repo.upsert_pattern(pattern)
    finally:
        repo.close()
    payload = [pattern.model_dump(mode="json") for pattern in patterns]
    if out is not None:
        out.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
    typer.echo(json.dumps(payload[:5], indent=2, sort_keys=True))
    if patterns:
        top = max(patterns, key=lambda pattern: pattern.support)
        src = f"{out} " if out is not None else ""
        typer.echo(f"\n# {len(patterns)} pattern(s) mined (top support {top.support}). Next, compile the top pattern:", err=True)
        typer.echo(f"etch compile pattern {src}--pattern-id top --out plan.yaml", err=True)


@mine_app.command("semantic-experiment")
def mine_semantic_experiment_command(
    db: Annotated[Path, typer.Option(help="SQLite database path.")] = Path(".etchplan.sqlite"),
    out: Annotated[Path | None, typer.Option(help="Write the full experiment report as JSON here.")] = None,
    min_support: Annotated[int, typer.Option(help="Minimum workflow support to mine.")] = 3,
    min_compile_support: Annotated[int, typer.Option(help="Only attempt to compile workflows at/above this support.")] = 3,
    label_overrides: Annotated[Path | None, typer.Option(help="JSON list of trusted (e.g. model-supplied) label overrides, each {trace_id, label, confidence, provenance, reasons}; adds the heuristic-vs-override comparison.")] = None,
) -> None:
    """Compare flat mining against cluster-aware (semantic) mining on the traces in --db.

    The roadmap's flat-vs-semantic experiment, runnable on any local capture: mines the traces both
    ways, compiles each candidate through the same `compile_pattern` path as `etch yield`, and reports
    compile yield plus weighted sequence purity per strategy. With --label-overrides it also reports the
    heuristic-vs-override effect (agreement, clusters, purity, yield). For the big public-dataset sweep
    streamed on Modal, see `modal/semantic_mining_experiment.py::sweep`."""
    overrides = json.loads(label_overrides.read_text(encoding="utf-8")) if label_overrides is not None else None
    repo = open_repo(db)
    try:
        traces = repo.list_traces()
    finally:
        repo.close()
    if not traces:
        raise typer.BadParameter(f"no traces in {db}, import or capture some first (see `etch import`)")
    report = flat_vs_semantic(traces, min_support=min_support, min_compile_support=min_compile_support, label_overrides=overrides)
    if overrides:
        report["override_effect"] = override_effect(traces, overrides, min_support=min_support, min_compile_support=min_compile_support)
    if out is not None:
        out.write_text(json.dumps(report, indent=2, sort_keys=True), encoding="utf-8")
    typer.echo(json.dumps(report, indent=2, sort_keys=True))


@patterns_app.command("show")
def patterns_show(
    pattern_id: Annotated[str | None, typer.Argument(help="Pattern identifier, or omit to show all.")] = None,
    db: Annotated[Path, typer.Option(help="SQLite database path.")] = Path(".etchplan.sqlite"),
) -> None:
    """Show mined patterns from SQLite."""
    repo = open_repo(db)
    try:
        payload = repo.get_pattern(pattern_id).model_dump(mode="json") if pattern_id else [pattern.model_dump(mode="json") for pattern in repo.list_patterns()]
    finally:
        repo.close()
    typer.echo(json.dumps(payload, indent=2, sort_keys=True))


@compile_app.command("pattern")
def compile_pattern_command(
    patterns_path: Annotated[Path | None, typer.Argument(help="JSON file from `etch mine patterns`; omit to read patterns from --db.")] = None,
    pattern_id: Annotated[str | None, typer.Option(help="Pattern id to compile; omit (or pass 'top') to pick the highest-support pattern.")] = None,
    out: Annotated[Path, typer.Option(help="Output plan YAML or JSON path.")] = Path("plan.yaml"),
    db: Annotated[Path, typer.Option(help="SQLite database path.")] = Path(".etchplan.sqlite"),
    rank_with_replay: Annotated[bool, typer.Option(help="Generate candidate variants and pick the safest-then-cheapest by executed replay.")] = False,
) -> None:
    """Compile one pattern into ExecutionPlan YAML or JSON.

    With no --pattern-id (or --pattern-id top) the highest-support pattern that actually compiles is
    chosen, so the offline quickstart needs no hand-copied hash id (not every mined pattern is
    compilable; free-text args can't be bound). With --rank-with-replay, candidate variants (e.g. with
    unconsumed reads eliminated) are each validated by executing them over trace-derived replay cases;
    the winner is written and the measured ranking is printed.
    """
    patterns, source = _list_patterns(patterns_path, db)
    if not patterns:
        raise typer.BadParameter(f"no patterns found in {source}, run `etch mine patterns` first")
    if pattern_id in (None, "top"):
        pattern = _select_compilable(sorted(patterns, key=lambda candidate: candidate.support, reverse=True))
        if pattern is None:
            raise typer.BadParameter("no mined pattern compiled into a routine (all have unbindable arguments), inspect with `etch patterns show`")
        typer.echo(f"selected pattern {pattern.pattern_id} (support {pattern.support}, {pattern.workflow_hint})")
    else:
        pattern = next((candidate for candidate in patterns if candidate.pattern_id == pattern_id), None)
        if pattern is None:
            raise typer.BadParameter(f"pattern not found in {source}: {pattern_id}")
    if rank_with_replay:
        candidates = synthesize_candidate_plans(pattern)
        harness = RefundReplayHarness()
        repo = open_repo(db)
        try:
            traces = repo.list_traces()
        finally:
            repo.close()
        if harness.supports_plan(candidates[0]) and traces:
            ranked = rank_candidates_by_replay(candidates, traces, harness)
            plan = ranked[0][0]
            typer.echo(json.dumps({"candidate_ranking": ranking_summary(ranked)}, indent=2, sort_keys=True))
        else:
            plan = candidates[0]
            typer.echo("replay ranking unavailable (no harness backing or no traces); wrote canonical candidate")
    else:
        try:
            plan = compile_pattern(pattern)
        except PlanSynthesisError as exc:
            typer.echo(f"cannot compile pattern {pattern.pattern_id}: {exc}", err=True)
            raise typer.Exit(1) from exc
    if out.suffix == ".json":
        write_plan_json(plan, out)
    else:
        write_plan_yaml(plan, out)
    repo = open_repo(db)
    try:
        repo.upsert_plan(plan)
    finally:
        repo.close()
    typer.echo(f"wrote {out}")


@compile_app.command("meta-tool")
def compile_meta_tool_command(
    patterns_path: Annotated[Path | None, typer.Argument(help="JSON from `etch mine patterns`; omit to read patterns from --db.")] = None,
    out: Annotated[Path, typer.Option(help="Output plan path for the compiled meta-tool.")] = Path("meta_tool.yaml"),
    db: Annotated[Path, typer.Option(help="SQLite database path.")] = Path(".etchplan.sqlite"),
    min_support: Annotated[int, typer.Option(help="Only consider patterns at/above this support.")] = 3,
    allow_mutation: Annotated[bool, typer.Option("--allow-mutation", help="Allow a bundle that contains a live mutation. Default off, mutating bundles are skipped for safety.")] = False,
) -> None:
    """Compile the best bundleable sub-sequence (a meta-tool) from mined workflows into a runnable plan.

    A meta-tool bundles a data-flow-connected run of steps into one deterministic call the agent can
    invoke; out-of-span data flows and free-text args become its input parameters. Useful when a whole
    workflow won't fully compile but contains structured, data-flow-connected sub-sequences worth bundling.
    The plan is also written to the meta-tool registry (~/.etchplan/meta_tools) so the MCP server exposes
    it as a callable bundle. By default mutating bundles are skipped (--allow-mutation to include them).
    """
    patterns, source = _list_patterns(patterns_path, db)
    candidates = [pattern for pattern in patterns if pattern.support >= min_support]
    if not candidates:
        raise typer.BadParameter(f"no patterns at support >= {min_support} in {source}, run `etch mine patterns` first")
    selected = _select_meta_tool(candidates, allow_mutation=allow_mutation)
    if selected is None:
        typer.echo("no bundleable meta-tool span compiled, needs a workload with structured, data-flow-connected tool calls (try --allow-mutation; ensure capture wasn't run with --no-capture-outputs)", err=True)
        raise typer.Exit(1)
    plan, signature, workflow_hint = selected
    (write_plan_json if out.suffix == ".json" else write_plan_yaml)(plan, out)
    registry_path = meta_tools_dir(create=True) / f"{plan.metadata.plan_id}.json"
    write_plan_json(plan, registry_path)
    repo = open_repo(db)
    try:
        repo.upsert_plan(plan)
    finally:
        repo.close()
    flow_note = f", {signature.get('varying_flows', 0)} value-varying / {signature.get('constant_flows', 0)} constant internal flow(s)"
    typer.echo(f"compiled meta-tool from '{workflow_hint}': {' → '.join(signature['bundles'])} ({signature['n_steps']} steps{flow_note})")
    typer.echo(f"  params (caller supplies): {', '.join(signature['params']) or 'none'}")
    typer.echo(f"  wrote {out}, run with: etch run {out} --input <inputs.json> --registry <module:attr>")


@validate_app.command("plan")
def validate_plan_command(
    plan_path: Annotated[Path, typer.Argument(help="ExecutionPlan YAML or JSON path.")],
    db: Annotated[Path, typer.Option(help="SQLite database path.")] = Path(".etchplan.sqlite"),
    out: Annotated[Path | None, typer.Option(help="Optional validation JSON report path.")] = None,
) -> None:
    """Validate an ExecutionPlan against recorded traces in SQLite.

    Plans fully backed by the sandbox harness are executed over trace-derived
    replay cases (measured); anything else falls back to the clearly labeled
    estimator_v0 assumptions.
    """
    plan = read_plan(plan_path)
    repo = open_repo(db)
    try:
        traces = repo.list_traces()
        harness = RefundReplayHarness()
        if harness.supports_plan(plan):
            run = validate_plan_by_execution(plan, traces, harness)
        else:
            run = validate_plan(plan, traces)
        repo.record_validation(run)
    finally:
        repo.close()
    payload = run.model_dump(mode="json")
    if out is not None:
        out.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
    typer.echo(json.dumps({"validation": payload, "savings": savings_summary(run)}, indent=2, sort_keys=True))


@plans_app.command("stats")
def plans_stats(
    db: Annotated[Path, typer.Option(help="SQLite database path.")] = Path(".etchplan.sqlite"),
    stale_after_days: Annotated[int, typer.Option(help="Flag plans unused for this many days as stale.")] = 30,
) -> None:
    """Show measured runtime ROI counters and lifecycle flags for compiled plans."""
    from datetime import datetime, timedelta

    repo = open_repo(db)
    try:
        by_id = {row["plan_id"]: row for row in repo.list_plan_stats()}
        # Include plans that have only shadowed (no real serves yet) so their trust evidence is visible.
        plan_ids = list(by_id) + [pid for pid in repo.shadow_plan_ids() if pid not in by_id]
        annotated = []
        for plan_id in plan_ids:
            row = by_id.get(plan_id, {"plan_id": plan_id, "invocations": 0, "successes": 0, "fallbacks": 0, "recoveries": 0, "last_used_at": None})
            invocations = row["invocations"] or 0
            fallback_rate = round(row["fallbacks"] / invocations, 4) if invocations else 0.0
            last_used = row.get("last_used_at")
            stale = False
            if last_used:
                stale = datetime.fromisoformat(last_used).replace(tzinfo=UTC) < datetime.now(UTC) - timedelta(days=stale_after_days)
            annotated.append(
                {
                    **row,
                    "fallback_rate": fallback_rate,
                    "stale": stale,
                    "drift_disabled": repo.plan_drift_disabled(plan_id, 0.15),
                    "shadow": repo.shadow_stats(plan_id),
                }
            )
    finally:
        repo.close()
    typer.echo(json.dumps(annotated, indent=2, sort_keys=True))


@plans_app.command("approve")
def plans_approve(
    plan_path: Annotated[Path, typer.Argument(help="ExecutionPlan YAML or JSON to approve (or revoke).")],
    db: Annotated[Path, typer.Option(help="SQLite database path holding the shadow evidence.")] = Path(".etchplan.sqlite"),
    status: Annotated[str, typer.Option(help="Approval status to set: 'approved' to trust, 'draft' to revoke.")] = "approved",
    min_matches: Annotated[int, typer.Option(help="Refuse approval unless the plan has at least this many shadow 'match' verdicts.")] = 0,
    max_mismatch_rate: Annotated[float, typer.Option(help="Refuse approval if the shadow mismatch rate (mismatch / decided) exceeds this.")] = 1.0,
    out: Annotated[Path | None, typer.Option(help="Write the updated plan here instead of in place.")] = None,
) -> None:
    """Approve a routine to serve (the approve-to-trust gate), checking accumulated shadow evidence.

    Run ``etch run --shadow`` to accumulate match/mismatch evidence, then approve with an evidence bar
    (e.g. ``--min-matches 20 --max-mismatch-rate 0.0``). Approval is written into the plan's
    ``metadata.approval_status``, a reviewable, git-tracked edit. ``etch run --require-approval`` then serves
    only approved routines, routing the rest to your agent."""
    plan = read_plan(plan_path)
    repo = open_repo(db)
    try:
        tally = repo.shadow_stats(plan.metadata.plan_id)
    finally:
        repo.close()
    matches, mismatches = tally.get("match", 0), tally.get("mismatch", 0)
    decided = matches + mismatches
    mismatch_rate = round(mismatches / decided, 4) if decided else 0.0
    if status == "approved":
        if matches < min_matches:
            typer.echo(f"refused: {matches} shadow match(es) < required --min-matches {min_matches} (run `etch run --shadow` to gather more)", err=True)
            raise typer.Exit(1)
        if mismatch_rate > max_mismatch_rate:
            typer.echo(f"refused: shadow mismatch rate {mismatch_rate} > --max-mismatch-rate {max_mismatch_rate} ({mismatches}/{decided} disagreed)", err=True)
            raise typer.Exit(1)
    plan.metadata.approval_status = status
    target = out or plan_path
    (write_plan_json if target.suffix == ".json" else write_plan_yaml)(plan, target)
    typer.echo(json.dumps({"plan_id": plan.metadata.plan_id, "approval_status": status, "written": str(target), "shadow_evidence": {"match": matches, "mismatch": mismatches, "mismatch_rate": mismatch_rate, **{k: v for k, v in tally.items() if k not in {"match", "mismatch"}}}}, indent=2, sort_keys=True))


def _load_obj(spec: str) -> Any:
    """Resolve a ``module.path:attribute`` spec to the referenced object, a Registry, a zero-arg factory
    returning one, or a fallback callable. Powers `etch run --registry/--fallback` (bring your own tools)."""
    import importlib
    import os
    import sys

    module_name, sep, attr = spec.partition(":")
    if not sep or not attr:
        raise typer.BadParameter(f"expected 'module:attribute', got {spec!r}")
    if os.getcwd() not in sys.path:  # load registries/tools from the user's project directory
        sys.path.insert(0, os.getcwd())
    try:
        module = importlib.import_module(module_name)
    except ImportError as exc:
        raise typer.BadParameter(f"could not import {module_name!r}: {exc}") from exc
    try:
        return getattr(module, attr)
    except AttributeError as exc:
        raise typer.BadParameter(f"{module_name!r} has no attribute {attr!r}") from exc


def _load_catalog(path: Path) -> ToolCatalog:
    """Load a tool catalog (the closed set of tools a generated plan may call) from JSON or YAML.

    Accepts either a bare list of tool rows or ``{"tools": [...]}``. Each row needs ``name``; optional
    ``mutability`` (default read_only), ``preconditions``/``postconditions``, and ``doc`` (API contract)."""
    import yaml

    text = path.read_text(encoding="utf-8")
    raw = yaml.safe_load(text) if path.suffix in {".yaml", ".yml"} else json.loads(text)
    rows = raw.get("tools", raw) if isinstance(raw, dict) else raw
    if not isinstance(rows, list):
        raise typer.BadParameter(f"catalog must be a list of tools or {{'tools': [...]}}, got {type(raw).__name__}")
    try:
        entries = [
            ToolCatalogEntry(
                name=row["name"],
                mutability=row.get("mutability", "read_only"),
                preconditions=list(row.get("preconditions", [])),
                postconditions=list(row.get("postconditions", [])),
                doc=row.get("doc", ""),
            )
            for row in rows
        ]
    except (KeyError, TypeError, AttributeError) as exc:
        raise typer.BadParameter(f"malformed catalog row in {path}: {exc}") from exc
    return ToolCatalog(entries=entries)


@jit_app.command("run")
def jit_run(
    instruction: Annotated[str, typer.Argument(help="The task/goal. Cached per distinct text; per-run argument VALUES go in --input.")],
    catalog: Annotated[Path, typer.Option(help="Tool catalog (JSON/YAML): the closed set of tools a generated plan may call.")],
    generator: Annotated[str, typer.Option(help="'module:attr' resolving to a plan generator, callable(instruction, catalog) -> ExecutionPlan | plan-dict | None (None declines). Bring your own (e.g. an LLM-backed generator).")],
    registry: Annotated[str | None, typer.Option(help="Bring your own tools: 'module:attr' -> Registry (or zero-arg factory). Omit to use the built-in refund demo.")] = None,
    input: Annotated[Path | None, typer.Option(help="JSON input payload that fills the generated plan. Omit for no inputs.")] = None,
    fallback: Annotated[str | None, typer.Option(help="Optional 'module:attr' callable run when the plan is rejected or a guard fails (your original agent).")] = None,
    no_cache: Annotated[bool, typer.Option("--no-cache", help="Skip the validated-plan cache (always re-generate).")] = False,
    cache_dir: Annotated[Path | None, typer.Option(help="Validated-plan cache directory (default: ~/.etchplan/jit_cache).")] = None,
) -> None:
    """Generate a plan for one task, validate it against the catalog, then execute it (or fall back).

    The generated plan executes ONLY if it (a) calls only catalog tools, (b) is a valid ExecutionPlan
    (mutation-safety enforced), and (c) passes static + invariant checks; any violation routes control
    to --fallback (your original agent) instead. Validated plans are cached by (task text, catalog), so
    a repeat task skips the generator entirely, the JIT payoff. Per-run argument values belong in
    --input (they fill one cached plan); distinct task text generates a distinct plan."""
    catalog_obj = _load_catalog(catalog)
    generator_fn = _load_obj(generator)
    if registry:
        bound = _load_obj(registry)
        reg: Any = bound() if callable(bound) else bound
    else:
        from etchplan_actions.refund_functions import build_refund_registry

        reg = build_refund_registry(SandboxRefundTools(load_default_state()))
    fallback_fn = _load_obj(fallback) if fallback else None
    inputs = json.loads(input.read_text(encoding="utf-8")) if input else {}
    cache = None if no_cache else JitCache(directory=cache_dir or jit_cache_dir())
    result = execute_per_task_cached(
        instruction, inputs, catalog_obj, generator_fn, reg,
        cache=cache, fallback_agent=fallback_fn, use_cache=not no_cache,
    )
    typer.echo(json.dumps(result, indent=2, sort_keys=True, default=str))


@serve_app.command("mcp-proxy")
def serve_mcp_proxy(
    upstream: Annotated[str, typer.Option(help="'module:attr' resolving to a zero-arg factory returning (call, tool_names): call(tool, args) -> result forwards to the real MCP server; tool_names is its tool surface to mirror.")],
    substitutions: Annotated[Path | None, typer.Option(help="Directory of approved single-call substitution JSON files to serve on match (default: none).")] = None,
    enforce: Annotated[bool, typer.Option("--enforce", help="Serve unapproved/mutating substitutions too (explicit opt-in). Default off: approve-to-serve, and never silently replace a mutation.")] = False,
) -> None:
    """Run an MCP proxy that fronts an upstream MCP server: serve approved single-call substitutions on
    match, forward everything else upstream.

    The proxy is the ONE place transparent substitution works, an in-harness pre-tool hook cannot return a
    synthetic tool result, but a proxy is the server from the agent's view. It substitutes SINGLE calls;
    multi-step bundles are exposed as added named tools by the `etchplan-mcp` server instead. Bring your own
    upstream connection via --upstream (an stdio MCP client to the real server). Requires the optional `mcp`
    extra: `pip install 'etchplan[mcp]'`."""
    from etchplan_mcp.server import build_proxy_server

    factory = _load_obj(upstream)
    call, tool_names = factory() if callable(factory) else factory
    server = build_proxy_server(
        call, list(tool_names),
        substitutions_dir=str(substitutions) if substitutions else None,
        enforce=enforce,
    )
    server.run()


@desktop_app.command("run")
def desktop_run(
    actions: Annotated[Path, typer.Argument(help="JSON list of desktop actions: [{\"op\": ..., \"app\": ..., \"args\": {...}}, ...]. Ops: open_app, activate_window, select_menu, click_ax, set_text_ax, keystroke, run_applescript, pixel_click.")],
    execute: Annotated[bool, typer.Option("--execute", help="ACTUALLY run the compiled AppleScript via osascript (live control of this Mac). Default off: compile and validate only. Live GUI control needs macOS Accessibility permission for the app running etch (System Settings > Privacy & Security > Accessibility).")] = False,
    approve_mutations: Annotated[bool, typer.Option("--approve-mutations", help="Allow approval-gated verbs (delete/quit/shutdown) to pass the safety screen.")] = False,
) -> None:
    """Compile a desktop routine to AppleScript, screen it for safety, then validate (or run with --execute).

    A desktop routine is a list of semantic macOS actions; it compiles to AppleScript screened by the
    osascript allowlist (no shell-out, no network, destructive verbs gated). Without --execute this only
    compiles and validates. With --execute it runs the script live via osascript, which controls this
    machine, so it is opt-in and gated, and your terminal/app must hold macOS Accessibility permission."""
    from etchplan_actions.desktop_ir import DesktopAction, compile_to_applescript, execute_applescript

    rows = json.loads(actions.read_text(encoding="utf-8"))
    plan = [DesktopAction(op=row["op"], app=row.get("app"), args=row.get("args", {})) for row in rows]
    script = compile_to_applescript(plan)
    result = execute_applescript(script, approve_mutations=approve_mutations, dry_run=not execute)
    typer.echo(script)
    typer.echo("---")
    typer.echo(json.dumps(result, indent=2, default=str))


@desktop_app.command("check")
def desktop_check(
    execute: Annotated[bool, typer.Option("--execute", help="ACTUALLY run the read-only probe via osascript (tests that this Mac grants control). Default off: compile and validate only.")] = False,
) -> None:
    """Run a SAFE read-only computer-use probe (list running processes via System Events).

    This is the 'make the call' check: it issues one read-only AppleScript that controls nothing and
    mutates nothing, but does require the same macOS Accessibility permission that live GUI routines need.
    Without --execute it only validates. With --execute it runs the probe: success means control is wired;
    a permission error means you must grant Accessibility to the app running etch and retry."""
    from etchplan_actions.desktop_ir import DesktopAction, compile_to_applescript, execute_applescript

    probe = [DesktopAction(op="run_applescript", args={"source": 'tell application "System Events" to get name of every process'})]
    script = compile_to_applescript(probe)
    result = execute_applescript(script, dry_run=not execute)
    typer.echo(json.dumps(result, indent=2, default=str))


@desktop_app.command("capture")
def desktop_capture(
    out: Annotated[Path | None, typer.Option(help="Raw-capture JSONL to append to (default: ~/.etchplan/desktop_capture.jsonl).")] = None,
    seconds: Annotated[float, typer.Option(help="How long to record before stopping.")] = 30.0,
    session_id: Annotated[str | None, typer.Option(help="Group these observations under a session id (default: a timestamped one).")] = None,
) -> None:
    """RECORD a live macOS GUI session into a desktop-capture trace (taps real input; macOS only).

    Listens for clicks and keystrokes for --seconds, resolving each click to the accessibility element
    under the cursor (its role, name, and menu path) so the recording binds to element NAMES, not
    pixels. Needs PyObjC (the 'desktop' extra) and macOS Accessibility permission for the app running
    etch; confirm with `etch desktop check --execute`. Import the result with
    `etch import desktop-capture`."""
    from etchplan_ingest.desktop_capture import record_session

    out = out or (state_dir() / "desktop_capture.jsonl")
    typer.echo(f"recording for {seconds:g}s -> {out} (move/click/type in the apps you want to capture; Ctrl-C to stop early)")
    try:
        result = record_session(out, seconds=seconds, session_id=session_id)
    except (RuntimeError, PermissionError) as exc:
        raise typer.BadParameter(str(exc)) from exc
    typer.echo(json.dumps(result, indent=2, default=str))


@desktop_app.command("compile-plan")
def desktop_compile_plan(
    actions: Annotated[Path, typer.Argument(help="JSON list of desktop actions (as for `etch desktop run`), e.g. a routine reconstructed from a captured trace.")],
    name: Annotated[str, typer.Option(help="Routine name (used in the plan id/workflow).")] = "routine",
    out: Annotated[Path, typer.Option(help="Where to write the ExecutionPlan.")] = Path("desktop_plan.json"),
    parameterize: Annotated[bool, typer.Option("--parameterize", help="Lift the routine's variable fields (typed text, field values) to plan inputs bound at run time, so it replays with fresh arguments instead of the captured values.")] = False,
) -> None:
    """Compile a desktop routine into an ExecutionPlan that rides the plan trust loop.

    The plan wraps the routine as one desktop.execute node behind a mutation_gate, so live replay gets
    the SAME trust surface as plan execution: shadow, `etch plans approve`, canary, drift kill-switch,
    and audit. Run it validate-only with `etch run <plan> --input <(echo {}) --registry
    etchplan_actions.desktop_registry:desktop_registry`, or live (controls this Mac) with
    `:desktop_registry_live`. With --parameterize, supply the variable fields via `etch run --input`."""
    from etchplan_actions.desktop_ir import DesktopAction

    rows = json.loads(actions.read_text(encoding="utf-8"))
    routine = [DesktopAction(op=row["op"], app=row.get("app"), args=row.get("args", {})) for row in rows]
    plan = compile_desktop_routine_to_plan(routine, name=name, parameterize=parameterize)
    write_plan_json(plan, out)
    params = list(plan.inputs["schema"].get("properties", {}))
    typer.echo(f"wrote {out} (plan_id={plan.metadata.plan_id}, {len(routine)} actions, approval_status={plan.metadata.approval_status}, inputs={params})")


@browser_app.command("compile-plan")
def browser_compile_plan(
    actions: Annotated[Path, typer.Argument(help="JSON list of browser actions: [{\"op\": navigate|click|type|key|fill|select, \"args\": {...}}, ...], e.g. a routine reconstructed from an agent browser capture.")],
    name: Annotated[str, typer.Option(help="Routine name (used in the plan id/workflow).")] = "routine",
    out: Annotated[Path, typer.Option(help="Where to write the ExecutionPlan.")] = Path("browser_plan.json"),
    parameterize: Annotated[bool, typer.Option("--parameterize", help="Lift the routine's typed text and field values to plan inputs bound at run time, so it replays with fresh arguments (the navigation target stays baked).")] = False,
) -> None:
    """Compile a browser routine into an ExecutionPlan that rides the plan trust loop.

    The plan wraps the routine as one browser.execute node behind a mutation_gate, so live replay gets
    the SAME trust surface as plan execution: shadow, `etch plans approve`, canary, drift kill-switch,
    and audit. Run it validate-only with `etch run <plan> --input <(echo {}) --registry
    etchplan_actions.browser_registry:browser_registry`, or live (drives a real browser via Playwright)
    with `:browser_registry_live`. With --parameterize, supply the typed fields via `etch run --input`."""
    from etchplan_actions.browser_ir import BrowserAction

    rows = json.loads(actions.read_text(encoding="utf-8"))
    routine = [BrowserAction(op=row["op"], args=row.get("args", {})) for row in rows]
    plan = compile_browser_routine_to_plan(routine, name=name, parameterize=parameterize)
    write_plan_json(plan, out)
    params = list(plan.inputs["schema"].get("properties", {}))
    typer.echo(f"wrote {out} (plan_id={plan.metadata.plan_id}, {len(routine)} actions, approval_status={plan.metadata.approval_status}, inputs={params})")


@app.command("run")
def run_plan(
    plan_path: Annotated[Path, typer.Argument(help="ExecutionPlan YAML or JSON path.")],
    input: Annotated[Path, typer.Option(help="JSON input payload.")],
    db: Annotated[Path, typer.Option(help="SQLite database path.")] = Path(".etchplan.sqlite"),
    audit: Annotated[Path | None, typer.Option(help="Optional audit JSONL output path.")] = None,
    registry: Annotated[str | None, typer.Option(help="Bring your own tools: 'module:attr' resolving to an etchplan_runtime.registry.Registry (or a zero-arg factory returning one). Omit to use the built-in refund demo.")] = None,
    fallback: Annotated[str | None, typer.Option(help="Optional 'module:attr' callable invoked when a guard fails or a node errors (your original agent). Omit to just record the fallback decision.")] = None,
    shadow: Annotated[bool, typer.Option(help="Shadow mode: run the routine AND --fallback on every call, compare them, record the agreement, and serve the agent's answer (gather trust evidence before trusting the routine).")] = False,
    comparator: Annotated[str | None, typer.Option(help="Shadow mode: 'module:attr' callable(routine_result, agent_result)->bool overriding the default structured-output match.")] = None,
    require_approval: Annotated[bool, typer.Option(help="Approve-to-trust gate: refuse to serve a routine whose metadata.approval_status is not 'approved', routing to --fallback instead.")] = False,
    canary: Annotated[bool, typer.Option(help="Gradual rollout: serve the routine for a stable hash-based slice of inputs (--canary-pct, default the plan's canary_percentage) and route the rest to --fallback.")] = False,
    canary_pct: Annotated[int | None, typer.Option(help="Override the canary slice percentage (0-100) for --canary.")] = None,
    harness: Annotated[str | None, typer.Option(help="Tag savings-ledger rows with the harness this serve ran under (claude-code | codex | opencode); shown in `etch report`.")] = None,
    session_id: Annotated[str | None, typer.Option(help="Tag savings-ledger rows with the agent session id, for per-session reporting.")] = None,
) -> None:
    """Execute an ExecutionPlan in the deterministic runtime (guards + gated mutations + fallback + audit).

    Bring your own agent with ``--registry my_tools:build_registry``: the plan runs deterministically against
    your bound tools, every mutation passes its policy gate, and any guard failure / node error routes to
    ``--fallback`` (your original agent) or is recorded. Default (no --registry) runs the built-in refund demo.

    Trust loop: ``--shadow`` runs the routine alongside your agent and records whether they agree (serving the
    agent); once the agreement evidence convinces you, set ``approval_status: approved`` in the plan and run
    with ``--require-approval`` to serve the routine behind the same fallback."""
    plan = read_plan(plan_path)
    inputs = json.loads(input.read_text(encoding="utf-8"))
    repo = open_repo(db)
    try:
        fallback_agent = _load_obj(fallback) if fallback else None
        compare_fn = _load_obj(comparator) if comparator else None
        kwargs = {"fallback_agent": fallback_agent, "shadow": shadow, "comparator": compare_fn, "require_approval": require_approval, "canary": canary, "canary_pct": canary_pct, "harness": harness, "session_id": session_id}
        if registry:
            built = _load_obj(registry)
            executor = PlanExecutor(plan, repository=repo, registry=(built() if callable(built) else built), **kwargs)
        else:
            tools = SandboxRefundTools(load_default_state(), repository=repo)
            executor = PlanExecutor(plan, tools, repository=repo, **kwargs)
        result = executor.run(inputs)
    finally:
        repo.close()
    if audit is not None:
        write_audit_jsonl(result, audit)
    typer.echo(json.dumps(result, indent=2, sort_keys=True))


def _list_patterns(patterns_path: Path | None, db: Path) -> tuple[list[Pattern], str]:
    """Return (patterns, human-readable source) from a JSON file when given, else from SQLite."""
    if patterns_path is not None:
        patterns = [Pattern.model_validate(item) for item in json.loads(patterns_path.read_text(encoding="utf-8"))]
        return patterns, str(patterns_path)
    repo = open_repo(db)
    try:
        return repo.list_patterns(), str(db)
    finally:
        repo.close()


def _select_compilable(patterns: list[Pattern]) -> Pattern | None:
    """Return the first pattern that compiles into a routine (caller pre-sorts by preference).

    Not every mined pattern is compilable, ones whose step arguments are free text (e.g. a
    user message) have unbindable args and `compile_pattern` rejects them, so auto-selection
    can't just take the highest-support pattern; it takes the highest-support one that compiles.
    """
    for pattern in patterns:
        try:
            compile_pattern(pattern)
            return pattern
        except (PlanSynthesisError, ValueError):
            continue
    return None


def _select_meta_tool(
    patterns: list[Pattern], allow_mutation: bool = False
) -> tuple[ExecutionPlan, dict[str, Any], str] | None:
    """Pick the best bundleable meta-tool span across patterns, or None.

    Skips patterns that fully compile (those are whole routines, not sub-bundles) and, unless
    ``allow_mutation``, skips spans containing a live mutation. Ranks the rest by (value-varying
    internal flows, total internal flows, step count), so a bundle whose data flow genuinely varies
    across the mined instances wins over one whose "flow" is an observed constant. The chosen span's
    flow evidence (``varying_flows``/``constant_flows``) is folded into the returned signature.
    """
    best: tuple[tuple[int, int, int], ExecutionPlan, dict[str, Any], str, dict[str, Any]] | None = None
    for pattern in patterns:
        try:
            compile_pattern(pattern)
            continue  # fully compilable -> use the whole routine (`etch compile pattern`), not a sub-bundle
        except (PlanSynthesisError, ValueError):
            pass
        for span in detect_meta_tool_spans(pattern):
            if span["has_mutation"] and not allow_mutation:
                continue  # a bundle that issues a live mutation is held back unless explicitly allowed
            try:
                plan, signature = compile_meta_tool(pattern, span["start_index"], span["end_index"])
            except (PlanSynthesisError, ValueError):
                continue
            score = (span.get("varying_flows", 0), span["internal_flows"], span["n_steps"])
            if best is None or score > best[0]:
                best = (score, plan, signature, pattern.workflow_hint, span)
    if best is None:
        return None
    _, plan, signature, workflow_hint, span = best
    signature = {**signature, "varying_flows": span.get("varying_flows", 0), "constant_flows": span.get("constant_flows", 0)}
    return plan, signature, workflow_hint


@app.command("ingest")
def ingest_command(
    harness: Annotated[str, typer.Option(help="claude-code | codex | opencode.")] = "claude-code",
    db: Annotated[Path, typer.Option(help="SQLite database path (default: the ~/.etchplan live-loop DB).")] = STATE_DB,
    events: Annotated[Path | None, typer.Option(help="Captured hook-events JSONL (default: the harness's ~/.etchplan capture file).")] = None,
    min_support: Annotated[int, typer.Option(help="Minimum pattern support to mine.")] = 2,
    min_compile_support: Annotated[int, typer.Option(help="Only attempt to compile patterns at/above this support.")] = 3,
    report_format: Annotated[str, typer.Option(help="Savings report to print after ingest: terminal | json | none.")] = "terminal",
    capture_outputs: Annotated[bool, typer.Option("--capture-outputs/--no-capture-outputs", help="Record redactable structured tool OUTPUTS (field paths + 200-char-truncated, redacted values) so cross-step data-flow bindings can be learned. Default ON; --no-capture-outputs stores only a length+hash (no output content).")] = True,
) -> None:
    """One-shot capture -> mine -> compile(draft) -> report pipeline for a harness's sessions.

    This is what a SessionEnd / Stop hook runs to keep routines fresh automatically. Honest by
    design: it imports captured events, mines repeated workflows, and ATTEMPTS to compile each
    high-support pattern into a draft routine, for free-text coding agents many patterns correctly
    REFUSE to compile (unbindable args), which the summary reports plainly. Compiled routines land
    as drafts (approval_status: draft); serve them only after shadow -> approve."""
    sources = _capture_sources()
    if harness not in sources:
        raise typer.BadParameter("harness must be one of: claude-code, codex, opencode")
    converter, default_path = sources[harness]
    events_path = events or default_path
    summary: dict[str, Any] = {
        "harness": harness, "events_file": str(events_path), "traces_imported": 0, "capture_outputs": capture_outputs,
        "patterns_mined": 0, "compiled_drafts": [], "refused": [], "errors": [],
    }
    if not events_path.exists():
        summary["status"] = "no_capture_file"
        typer.echo(json.dumps(summary, indent=2, sort_keys=True))
        return
    traces = converter(events_path, capture_output_shape=capture_outputs)
    repo = open_repo(db)
    try:
        for trace in traces:
            repo.upsert_trace(trace)
        summary["traces_imported"] = len(traces)
        patterns = mine_patterns(repo.list_traces(), min_support=min_support)
        for pattern in patterns:
            repo.upsert_pattern(pattern)
        summary["patterns_mined"] = len(patterns)
        for pattern in patterns:
            if pattern.support < min_compile_support:
                continue
            try:
                plan = compile_pattern(pattern)
            except (PlanSynthesisError, ValueError) as exc:
                summary["refused"].append({"pattern_id": pattern.pattern_id, "workflow_hint": pattern.workflow_hint, "support": pattern.support, "reason": str(exc)})
                continue
            except Exception as exc:  # auto-pipeline must not crash a SessionEnd hook on a surprise
                summary["errors"].append({"pattern_id": pattern.pattern_id, "error": f"{type(exc).__name__}: {exc}"})
                continue
            repo.upsert_plan(plan)
            summary["compiled_drafts"].append({"plan_id": plan.metadata.plan_id, "workflow_hint": pattern.workflow_hint, "support": pattern.support, "approval_status": plan.metadata.approval_status})
        totals = repo.savings_totals()
    finally:
        repo.close()
    summary["status"] = "ok"
    typer.echo(json.dumps(summary, indent=2, sort_keys=True))
    if report_format == "json":
        typer.echo(json.dumps({"savings": totals}, indent=2, sort_keys=True))
    elif report_format != "none":
        typer.echo("")
        typer.echo(render_savings_report(totals, "terminal"))


_REFUSAL_HINTS = {
    "unbindable_arguments": "free-text args that can't be bound from inputs/prior outputs (the coding-churn signature)",
    "mutating_without_idempotency": "a live mutation without an idempotency key",
    "missing_mutation_gate": "a live mutation without a mutation-gate node",
    "no_tool_calls": "no executable tool steps to compile",
    "unresolved_binding": "an argument with no resolvable data-flow binding",
    "no_domain_compiler": "no domain compiler exists for this workflow",
    "other": "other compile constraint",
}


def _refusal_category(message: str) -> str:
    """Bucket a compile-refusal message into a coarse, reportable reason."""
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


def _compute_yield(patterns: list[Pattern], min_compile_support: int) -> dict[str, Any]:
    """Attempt to compile each recurring pattern and tally compiled vs. refused (by reason).

    Pure over a list of mined patterns so it's unit-testable without a database. This is the
    measurement behind `etch yield`: of the repeated workflows in a real capture, what fraction
    compile into deterministic routines, and why do the rest refuse?
    """
    attempted = [pattern for pattern in patterns if pattern.support >= min_compile_support]
    compiled: list[dict[str, Any]] = []
    refused: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    histogram: dict[str, int] = {}
    binding_sources: dict[str, int] = {}  # arg-binding kinds across COMPILED routines
    meta_tool_detail: list[dict[str, Any]] = []  # bundleable sub-sequences within REFUSED workflows
    for pattern in attempted:
        try:
            plan = compile_pattern(pattern)
        except (PlanSynthesisError, ValueError) as exc:
            category = _refusal_category(str(exc))
            histogram[category] = histogram.get(category, 0) + 1
            refused.append({"workflow_hint": pattern.workflow_hint, "support": pattern.support, "category": category, "reason": str(exc)})
            spans = detect_meta_tool_spans(pattern)
            if spans:
                meta_tool_detail.append({"workflow_hint": pattern.workflow_hint, "support": pattern.support, "spans": spans})
            continue
        except Exception as exc:  # never let a surprising pattern crash the measurement
            errors.append({"workflow_hint": pattern.workflow_hint, "support": pattern.support, "error": f"{type(exc).__name__}: {exc}"})
            continue
        for step in pattern.steps:
            for binding in step.arg_bindings.values():
                kind = binding.split(":", 1)[0]
                binding_sources[kind] = binding_sources.get(kind, 0) + 1
        compiled.append({"plan_id": plan.metadata.plan_id, "workflow_hint": pattern.workflow_hint, "support": pattern.support})
    return {
        "recurring_workflows": len(patterns),
        "compile_attempted": len(attempted),
        "compiled": len(compiled),
        "refused": len(refused),
        "errors": len(errors),
        "compile_yield": round(len(compiled) / len(attempted), 4) if attempted else 0.0,
        "refusal_histogram": histogram,
        # Where compiled routines source their arguments. `flow` = a value taken from a prior
        # tool's OUTPUT (the binding that makes a routine generalize across instances). Zero `flow`
        # bindings when routines have multiple steps is the hard-coding signature, often a symptom
        # of capture that dropped tool-output structure (see `flow_bindings`).
        "binding_sources": binding_sources,
        "flow_bindings": binding_sources.get("flow", 0),
        "compiled_workflows": sorted(compiled, key=lambda row: -row["support"]),
        "refused_workflows": sorted(refused, key=lambda row: -row["support"]),
        "error_workflows": errors,
        # Bundleable data-flow-connected sub-sequences found inside REFUSED workflows, value
        # recoverable as meta-tools (the agent calls the bundle; intermediate args flow internally).
        "meta_tool_spans": sum(len(detail["spans"]) for detail in meta_tool_detail),
        "meta_tool_steps": sum(span["n_steps"] for detail in meta_tool_detail for span in detail["spans"]),
        # Of the detected spans' internal data flows, how many took a value-VARYING source across the
        # mined occurrences (a genuine dependency) vs. a constant one (observationally a const, not
        # evidence the bundle generalizes). A span with flows but zero varying is a weak candidate.
        "meta_tool_varying_flows": sum(span.get("varying_flows", 0) for detail in meta_tool_detail for span in detail["spans"]),
        "meta_tool_constant_flows": sum(span.get("constant_flows", 0) for detail in meta_tool_detail for span in detail["spans"]),
        "meta_tool_detail": sorted(meta_tool_detail, key=lambda row: -row["support"]),
    }


def _yield_takeaway(report: dict[str, Any]) -> str:
    """One honest, actionable sentence summarizing a yield report."""
    attempted = report["compile_attempted"]
    if attempted == 0:
        return "No workflow recurred often enough to attempt compilation, capture more, or lower --min-compile-support."
    if report["compiled"] == 0:
        if report.get("meta_tool_spans", 0):
            varying = report.get("meta_tool_varying_flows", 0)
            return f"No full routines compiled, but {report['meta_tool_spans']} data-flow-connected sub-sequence(s) could bundle into meta-tools ({varying} with genuine value-varying data flow), see the meta-tool opportunity above; shadow before trusting."
        top = max(report["refusal_histogram"].items(), key=lambda kv: kv[1])[0] if report["refusal_histogram"] else "other"
        if top == "unbindable_arguments":
            return "Nothing compiled: this workload is free-text (coding-style) churn. Etchplan compiles STRUCTURED tool/API/MCP workflows, point it at one of those."
        return f"Nothing compiled (mostly {top}). See the refusal reasons above for what's blocking compilation."
    return f"{report['compiled']}/{attempted} recurring workflows compiled, shadow them with `etch run --shadow` before trusting any."


def _render_yield(report: dict[str, Any]) -> str:
    """Render a yield report as a boxed terminal panel."""
    lines = ["┌─ Etchplan, compile yield " + "─" * 33]
    lines.append(f"│ traces evaluated:    {report['traces_evaluated']}")
    lines.append(f"│ recurring workflows: {report['recurring_workflows']}  (support ≥ {report['min_support']})")
    attempted = report["compile_attempted"]
    lines.append(f"│ compile-attempted:   {attempted}  (support ≥ {report['min_compile_support']})")
    pct = round(report["compile_yield"] * 100)
    lines.append(f"│ compiled:            {report['compiled']}   →   compile yield: {pct}%  ({report['compiled']}/{attempted})")
    if report["refusal_histogram"]:
        lines.append("│ refused, by reason:")
        for category, count in sorted(report["refusal_histogram"].items(), key=lambda kv: -kv[1]):
            lines.append(f"│   {category} ×{count}, {_REFUSAL_HINTS.get(category, '')}")
    if report["compiled"]:
        sources = report.get("binding_sources", {})
        rendered_sources = ", ".join(f"{kind}×{n}" for kind, n in sorted(sources.items(), key=lambda kv: -kv[1])) or "none"
        lines.append(f"│ compiled-routine arg bindings: {rendered_sources}")
        if report.get("flow_bindings", 0) == 0:
            lines.append("│   ⚠ 0 data-flow bindings: routines bind no values from prior tool OUTPUTS -")
            lines.append("│     likely hard-coding, or your capture dropped output structure. Verify cross-instance.")
    if report.get("meta_tool_spans", 0):
        vary, const = report.get("meta_tool_varying_flows", 0), report.get("meta_tool_constant_flows", 0)
        lines.append(f"│ meta-tool opportunity (in refused workflows): {report['meta_tool_spans']} bundleable sub-sequence(s), {report['meta_tool_steps']} step(s)")
        lines.append(f"│   internal data-flows: {vary} value-varying (genuine), {const} constant (observationally a const)")
        for detail in report.get("meta_tool_detail", [])[:3]:
            for span in detail["spans"][:2]:
                mutation = " ⚠mutation" if span.get("has_mutation") else ""
                lines.append(f"│   ▸ {detail['workflow_hint']}: {span['start']} → {span['end']} ({span['n_steps']} steps, {span['internal_flows']} internal data-flow / {span.get('varying_flows', 0)} varying, {span['params']} param{mutation})")
    ranked = sorted(
        [("compiled", row) for row in report["compiled_workflows"]] + [("refused", row) for row in report["refused_workflows"]],
        key=lambda item: -item[1]["support"],
    )[:5]
    if ranked:
        lines.append("│ top recurring workflows:")
        for status, row in ranked:
            tag = "compiled ✓" if status == "compiled" else f"refused: {row.get('category')}"
            lines.append(f"│   ▸ {row['workflow_hint']} (support {row['support']}), {tag}")
    lines.append("└" + "─" * 60)
    lines.append(_yield_takeaway(report))
    return "\n".join(lines)


@app.command("yield")
def yield_command(
    harness: Annotated[str | None, typer.Option(help="Import a harness capture first: claude-code | codex | opencode. Omit to mine traces already in --db.")] = None,
    events: Annotated[Path | None, typer.Option(help="Captured hook-events JSONL to import (default: the harness's ~/.etchplan capture file). Requires --harness.")] = None,
    db: Annotated[Path, typer.Option(help="SQLite database to mine.")] = Path(".etchplan.sqlite"),
    min_support: Annotated[int, typer.Option(help="Minimum support for a workflow to count as recurring.")] = 2,
    min_compile_support: Annotated[int, typer.Option(help="Only attempt to compile workflows at/above this support.")] = 3,
    out: Annotated[Path | None, typer.Option(help="Write the full yield report as JSON here (the publishable artifact).")] = None,
    format: Annotated[str, typer.Option(help="terminal | json.")] = "terminal",
    capture_outputs: Annotated[bool, typer.Option("--capture-outputs/--no-capture-outputs", help="When importing a capture: record redactable structured tool OUTPUTS (field paths + truncated, redacted values) so flow bindings/meta-tools can be learned. Default ON; --no-capture-outputs stores only a length+hash.")] = True,
) -> None:
    """Measure natural compile yield on a real workload, the number the benchmarks can't give you.

    Of the repeated workflows in a real capture, what fraction compile into deterministic routines,
    and *why* do the rest refuse (bucketed: unbindable free-text args, mutation without idempotency, …)?
    Point it at a real STRUCTURED workload (a support/ops/API/MCP agent, not coding churn). This only
    MEASURES, it mines and attempts compilation, serves nothing, and never claims a saving."""
    repo = open_repo(db)
    try:
        imported = 0
        if harness is not None or events is not None:
            if harness is None:
                raise typer.BadParameter("--events requires --harness (to pick the right capture converter)")
            sources = _capture_sources()
            if harness not in sources:
                raise typer.BadParameter("harness must be one of: claude-code, codex, opencode")
            converter, default_path = sources[harness]
            events_path = events or default_path
            if not events_path.exists():
                raise typer.BadParameter(f"no capture file at {events_path} (run `etch setup {harness} --write` and use your agent first)")
            for trace in converter(events_path, capture_output_shape=capture_outputs):
                repo.upsert_trace(trace)
                imported += 1
        traces = repo.list_traces()
        patterns = mine_patterns(traces, min_support=min_support)
        for pattern in patterns:
            repo.upsert_pattern(pattern)
        report = _compute_yield(patterns, min_compile_support)
    finally:
        repo.close()
    report.update({"traces_evaluated": len(traces), "traces_imported": imported, "min_support": min_support, "min_compile_support": min_compile_support})
    if out is not None:
        out.write_text(json.dumps(report, indent=2, sort_keys=True), encoding="utf-8")
    if format == "json":
        typer.echo(json.dumps(report, indent=2, sort_keys=True))
        return
    typer.echo(_render_yield(report))
    if out is not None:
        typer.echo(f"\nwrote yield artifact → {out}")


def _open_path(path: Path) -> None:
    """Best-effort open a file in the OS default app (macOS ``open``, Linux ``xdg-open``)."""
    import shutil
    import subprocess

    opener = "open" if shutil.which("open") else ("xdg-open" if shutil.which("xdg-open") else None)
    if opener:
        subprocess.run([opener, str(path)], check=False)


def _fire_notification(message: str) -> None:
    """Best-effort OS desktop notification (macOS ``osascript``, Linux ``notify-send``)."""
    import shutil
    import subprocess

    if shutil.which("osascript"):
        subprocess.run(["osascript", "-e", f'display notification {json.dumps(message)} with title "Etchplan"'], check=False)
    elif shutil.which("notify-send"):
        subprocess.run(["notify-send", "Etchplan", message], check=False)


@app.command("report")
def report_command(
    db: Annotated[Path, typer.Option(help="SQLite database path (default: the ~/.etchplan live-loop DB).")] = STATE_DB,
    format: Annotated[str, typer.Option(help="Output: terminal | statusline | json | notify | html.")] = "terminal",
    plan_id: Annotated[str | None, typer.Option(help="Limit to one plan (default: all plans).")] = None,
    out: Annotated[Path | None, typer.Option(help="(html) Write the report here (default ~/.etchplan/report.html).")] = None,
    open_report: Annotated[bool, typer.Option("--open/--no-open", help="(html) open the report in your browser; (notify) fire an OS desktop notification.")] = False,
) -> None:
    """Show how much money and time compiled routines have saved (from the run_savings ledger).

    Renders the savings ledger as a terminal panel, a one-line ``statusline`` (wire it into a harness
    statusLine), machine ``json``, an OS-``notify`` message, or a self-contained ``html`` report
    screen. Every figure carries its basis + provenance: savings are exact only under a declared
    measurement basis, on a subscription you save quota/messages, not invoice dollars."""
    if format not in REPORT_FORMATS:
        raise typer.BadParameter(f"format must be one of: {', '.join(REPORT_FORMATS)}")
    repo = open_repo(db)
    try:
        totals = repo.savings_totals(plan_id)
    finally:
        repo.close()
    rendered = render_savings_report(totals, format)
    if format == "html":
        target = out or (state_dir(create=True) / "report.html")
        target.write_text(rendered, encoding="utf-8")
        typer.echo(f"wrote HTML report to {target}")
        if open_report:
            _open_path(target)
        return
    typer.echo(rendered)
    if format == "notify" and open_report:
        _fire_notification(savings_notification(totals))


@app.command("demo")
def demo_command(
    keep: Annotated[bool, typer.Option(help="Keep the temp working directory instead of deleting it.")] = False,
) -> None:
    """Run the whole offline loop end-to-end on a bundled example, import, mine, compile, validate, run.

    Self-contained: no agent, no API keys, and nothing written to your working directory (it uses a
    throwaway temp dir). A one-command first run that shows the full loop and a compiled routine replaying
    deterministically; the toy keeps one model-backed step, so it cuts cost rather than reaching $0 (the
    fully-compiled $0 case is the real-API reproduction under examples/real_traces)."""
    import shutil
    import tempfile

    from etchplan_actions.demo import demo_input, demo_traces

    workdir = Path(tempfile.mkdtemp(prefix="etch-demo-"))
    db = workdir / "demo.sqlite"
    try:
        traces_path = workdir / "traces.jsonl"
        traces_path.write_text("\n".join(json.dumps(record, sort_keys=True) for record in demo_traces()) + "\n", encoding="utf-8")
        traces = read_jsonl(traces_path)
        repo = open_repo(db)
        try:
            for trace in traces:
                repo.upsert_trace(trace)
            typer.echo(f"→ imported {len(traces)} toy refund traces")

            patterns = mine_patterns(repo.list_traces(), min_support=5)
            for pattern in patterns:
                repo.upsert_pattern(pattern)
            if not patterns:
                typer.echo("demo: no patterns mined (unexpected)", err=True)
                raise typer.Exit(1)
            top = max(patterns, key=lambda pattern: pattern.support)
            typer.echo(f"→ mined {len(patterns)} pattern(s); top: {top.workflow_hint} (support {top.support})")

            plan = None
            for pattern in sorted(patterns, key=lambda pattern: pattern.support, reverse=True):
                try:
                    plan = compile_pattern(pattern)
                    break
                except (PlanSynthesisError, ValueError):
                    continue
            if plan is None:
                typer.echo("demo: no pattern compiled into a routine (unexpected)", err=True)
                raise typer.Exit(1)
            repo.upsert_plan(plan)
            write_plan_yaml(plan, workdir / "plan.yaml")
            typer.echo(f"→ compiled guarded routine {plan.metadata.plan_id}")

            harness = RefundReplayHarness()
            run = validate_plan_by_execution(plan, repo.list_traces(), harness) if harness.supports_plan(plan) else validate_plan(plan, repo.list_traces())
            repo.record_validation(run)
            summary = savings_summary(run)
            typer.echo(f"→ validated by replay over {summary['traces_evaluated']} case(s): {run.status.value}")

            tools = SandboxRefundTools(load_default_state(), repository=repo)
            result = PlanExecutor(plan, tools, repository=repo).run(demo_input())
        finally:
            repo.close()
        typer.echo(f"→ ran the routine on one request: status={result.get('status')}, model calls={result.get('stats', {}).get('model_node_calls', 0)}")

        baseline = float(summary["baseline_cost_usd"])
        compiled = float(summary["compiled_cost_usd"])
        typer.echo("")
        typer.echo(f"  Compiled routine vs the agent baseline, measured by replaying {summary['traces_evaluated']} trace case(s):")
        typer.echo(f"    cost:      ${baseline:.4f}  →  ${compiled:.4f}   (saved ${float(summary['cost_saved_usd']):.4f})")
        typer.echo(f"    latency:   {float(summary['latency_saved_ms']):.0f} ms saved")
        typer.echo(f"    LLM calls: {float(summary['llm_calls_saved']):.0f} eliminated")
        typer.echo("")
        typer.echo("  That's the full capture → mine → compile → validate → run loop, offline and deterministic.")
        typer.echo("  (This toy keeps one model-backed extract step, so it isn't fully $0; on AppWorld a")
        typer.echo("  fully-compiled recurring solve replays at $0 and ~580× faster, see docs/results.md.)")
        typer.echo("  Try it on your own agent:  etch setup claude-code --write   (then  etch doctor)")
    finally:
        if keep:
            typer.echo(f"\n(kept demo working dir: {workdir})")
        else:
            shutil.rmtree(workdir, ignore_errors=True)


def _capture_file_status(path: Path) -> dict[str, Any]:
    """Summarize a capture JSONL file: existence, event count, and last-event timestamp."""
    if not path.exists():
        return {"exists": False, "events": 0, "last_ts": None}
    events = 0
    last_ts: str | None = None
    for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        if not line.strip():
            continue
        events += 1
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        last_ts = obj.get("etchplan_ts") or obj.get("aec_ts") or last_ts
    return {"exists": True, "events": events, "last_ts": last_ts}


def _ago(iso_ts: str | None) -> str:
    """Render an ISO timestamp as a short relative age (e.g. ``3m ago``)."""
    if not iso_ts:
        return "unknown time"
    from datetime import datetime

    try:
        ts = datetime.fromisoformat(str(iso_ts).replace("Z", "+00:00"))
    except ValueError:
        return str(iso_ts)
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=UTC)
    secs = int((datetime.now(UTC) - ts).total_seconds())
    if secs < 0:
        return "just now"
    if secs < 60:
        return f"{secs}s ago"
    if secs < 3600:
        return f"{secs // 60}m ago"
    if secs < 86400:
        return f"{secs // 3600}h ago"
    return f"{secs // 86400}d ago"


def _hook_wired(harness: str) -> tuple[bool, str]:
    """Best-effort check that the capture hook (claude-code/codex) or plugin (opencode) is installed."""
    home = Path.home()
    if harness == "claude-code":
        settings = home / ".claude" / "settings.json"
        if not settings.exists():
            return False, f"{settings} not found"
        try:
            data = json.loads(settings.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            return False, f"could not read {settings}: {exc}"
        commands: list[str] = []
        for entries in (data.get("hooks") or {}).values():
            for entry in entries if isinstance(entries, list) else []:
                for hook in (entry.get("hooks") or []) if isinstance(entry, dict) else []:
                    cmd = hook.get("command") if isinstance(hook, dict) else None
                    if isinstance(cmd, str):
                        commands.append(cmd)
        wired = any("etch-claude-hook" in cmd or "/.etchplan/" in cmd for cmd in commands)
        return wired, (f"wired into {settings}" if wired else f"no Etchplan hook in {settings}")
    if harness == "codex":
        hooks = home / ".codex" / "hooks.json"
        if not hooks.exists():
            return False, f"{hooks} not found"
        text = hooks.read_text(encoding="utf-8", errors="ignore")
        wired = "etch-codex-hook" in text or ".etchplan" in text
        return wired, (f"wired into {hooks}" if wired else f"no Etchplan hook in {hooks}")
    # opencode: the plugin dir name is `plugin` on some versions, `plugins` on others.
    found = [
        str(path)
        for path in (
            home / ".config" / "opencode" / "plugin" / "etchplan.ts",
            home / ".config" / "opencode" / "plugins" / "etchplan.ts",
        )
        if path.exists()
    ]
    return bool(found), ("installed: " + ", ".join(found) if found else "no etchplan.ts in ~/.config/opencode/plugin(s)/")


_HARNESS_HINTS = {
    "claude-code": None,
    "codex": "Codex won't run an Untrusted hook, trust it via `codex` → /hooks (or pass --dangerously-bypass-hook-trust for headless).",
    "opencode": "opencode's plugin dir is `plugin` vs `plugins` depending on version, `etch setup` installs both.",
}


def _doctor_report(harnesses: list[str], db: Path) -> dict[str, Any]:
    """Assemble doctor diagnostics: etch on PATH, the live DB, and per-harness capture status."""
    import shutil

    sources = _capture_sources()
    trace_count = None
    if db.exists():
        repo = open_repo(db)
        try:
            trace_count = len(repo.list_traces())
        finally:
            repo.close()
    report: dict[str, Any] = {
        "etch_on_path": shutil.which("etch"),
        "live_db": {"path": str(db), "exists": db.exists(), "traces": trace_count},
        "harnesses": {},
    }
    for harness in harnesses:
        wired, detail = _hook_wired(harness)
        _, capture_path = sources[harness]
        report["harnesses"][harness] = {
            "hook_wired": wired,
            "hook_detail": detail,
            "capture_path": str(capture_path),
            "capture": _capture_file_status(capture_path),
            "hint": _HARNESS_HINTS.get(harness),
        }
    return report


def _render_doctor(report: dict[str, Any]) -> str:
    """Render a doctor report as a readable checklist."""
    ok, warn, bad = "[✓]", "[!]", "[✗]"
    lines = ["Etchplan doctor", "", "general:"]
    etch_path = report["etch_on_path"]
    if etch_path:
        lines.append(f"  {ok} etch on PATH ({etch_path})")
    else:
        lines.append(f"  {warn} etch not on PATH, installed hooks fall back to `python -m etchplan_cli.main`")
        lines.append("      → install globally:  uv tool install git+https://github.com/Egoist-Machines/etchplan")
    ldb = report["live_db"]
    if ldb["exists"]:
        lines.append(f"  {ok} live-loop DB {ldb['path']}, {ldb['traces']} trace(s)")
    else:
        lines.append(f"  {warn} no live-loop DB yet at {ldb['path']} (created on first ingest)")
    for harness, info in report["harnesses"].items():
        lines.append("")
        lines.append(f"{harness}:")
        lines.append(f"  {ok if info['hook_wired'] else bad} capture hook, {info['hook_detail']}")
        if not info["hook_wired"]:
            lines.append(f"      → run: etch setup {harness} --write")
        cap = info["capture"]
        if cap["exists"] and cap["events"]:
            lines.append(f"  {ok} capturing, {cap['events']} event(s) in {info['capture_path']} (last {_ago(cap['last_ts'])})")
        elif cap["exists"]:
            lines.append(f"  {warn} capture file exists but has no events yet: {info['capture_path']}")
        else:
            lines.append(f"  {bad} no events captured yet ({info['capture_path']})")
        if info["hint"] and (not info["hook_wired"] or not cap["events"]):
            lines.append(f"      ⚠ {info['hint']}")
    return "\n".join(lines)


@app.command("doctor")
def doctor_command(
    harness: Annotated[str | None, typer.Argument(help="Check one harness: claude-code | codex | opencode. Omit to check all.")] = None,
    db: Annotated[Path, typer.Option(help="Live-loop SQLite DB to check for received traces.")] = STATE_DB,
    json_out: Annotated[bool, typer.Option("--json", help="Emit machine-readable JSON instead of a checklist.")] = False,
) -> None:
    """Check that capture is wired up and actually flowing: hook installed, events landing, DB receiving.

    Closes the loop on the setup footguns, a Codex hook that's installed but Untrusted (so it silently
    never runs), or an opencode plugin in the wrong dir (`plugin` vs `plugins` by version)."""
    if harness is not None and harness not in {"claude-code", "codex", "opencode"}:
        raise typer.BadParameter("harness must be one of: claude-code, codex, opencode")
    harnesses = [harness] if harness else ["claude-code", "codex", "opencode"]
    report = _doctor_report(harnesses, db)
    if json_out:
        typer.echo(json.dumps(report, indent=2, sort_keys=True))
    else:
        typer.echo(_render_doctor(report))


def _resolve_etch() -> str:
    """Resolve how a generated script should invoke etch (prefer a single console-script path)."""
    import shutil
    import sys

    found = shutil.which("etch")
    if found:
        return found
    return f"{sys.executable} -m etchplan_cli.main"


def _write_script(path: Path, content: str) -> None:
    """Write an executable helper script."""
    path.write_text(content, encoding="utf-8")
    path.chmod(0o755)


def _merge_claude_settings(snippet: dict[str, Any], settings_path: Path) -> Path | None:
    """Merge a setup snippet into settings.json: append hook entries, set statusLine. Returns the backup path."""
    settings = json.loads(settings_path.read_text(encoding="utf-8")) if settings_path.exists() else {}
    backup = settings_path.with_suffix(".json.etchplan-backup")
    if settings_path.exists():
        backup.write_text(settings_path.read_text(encoding="utf-8"), encoding="utf-8")
    for key, value in snippet.items():
        if key == "hooks":
            hooks = settings.setdefault("hooks", {})
            for event_name, entries in value.items():
                existing = hooks.setdefault(event_name, [])
                for entry in entries:
                    if entry not in existing:
                        existing.append(entry)
        else:
            settings[key] = value  # statusLine etc. -> set/overwrite
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    settings_path.write_text(json.dumps(settings, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return backup if backup.exists() else None


def _merge_codex_hooks(existing: dict[str, Any], config: dict[str, Any]) -> dict[str, Any]:
    """Append-merge a Codex hooks config (PascalCase events) into an existing hooks.json dict."""
    merged = dict(existing)
    hooks = merged.setdefault("hooks", {})
    for event_name, entries in config.get("hooks", {}).items():
        bucket = hooks.setdefault(event_name, [])
        for entry in entries:
            if entry not in bucket:
                bucket.append(entry)
    return merged


def _print_setup_followup(harness: str, db: str) -> None:
    """Print the honest 'what happens next' guidance after a setup."""
    typer.echo("")
    typer.echo("what happens next:")
    typer.echo(f"  - your {harness} sessions are captured to ~/.etchplan; the auto-pipeline mines + compiles drafts on session/turn end")
    typer.echo(f'  - see savings anytime:  etch report --db "{db}"   (terminal | statusline | json | notify | html)')
    typer.echo("  - free-text coding churn won't compile (unbindable args), savings accrue on structured tool/API/MCP routines")
    typer.echo("  - to serve a routine live: `etch run --shadow` to gather evidence, `etch plans approve`, then `etch setup --serve plan.json:module:registry`")


MCP_CLIENTS = ("claude-code", "claude-desktop", "cursor", "codex")


def _resolve_etchplan_mcp(override: str | None = None) -> str:
    """Resolve how a client config should launch the Etchplan MCP server (stdio).

    Prefer the installed ``etchplan-mcp`` console script; fall back to ``uvx`` (zero-install) and
    finally a module invocation, so the written config works whether or not Etchplan is on PATH.
    """
    import shutil
    import sys

    if override:
        return override
    found = shutil.which("etchplan-mcp")
    if found:
        return found
    if shutil.which("uvx"):
        return "uvx --from etchplan[mcp] etchplan-mcp"
    return f"{sys.executable} -m etchplan_mcp.server"


def _mcp_config_target(client: str) -> tuple[str, Path]:
    """Return ``(format, path)`` for a client's MCP config. ``format`` is ``'json'`` or ``'toml'``.

    claude-code: project-scoped ``./.mcp.json`` (visible, committable, what Claude Code reads per
    project). claude-desktop / cursor: the user config JSON. codex: ``~/.codex/config.toml``.
    """
    import sys

    home = Path.home()
    if client == "claude-code":
        return "json", Path.cwd() / ".mcp.json"
    if client == "cursor":
        return "json", home / ".cursor" / "mcp.json"
    if client == "codex":
        return "toml", home / ".codex" / "config.toml"
    if client == "claude-desktop":
        if sys.platform == "darwin":
            return "json", home / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"
        if sys.platform == "win32":
            import os

            return "json", Path(os.environ.get("APPDATA", str(home))) / "Claude" / "claude_desktop_config.json"
        return "json", home / ".config" / "Claude" / "claude_desktop_config.json"
    raise typer.BadParameter(f"unknown client {client!r}; choose from: {', '.join(MCP_CLIENTS)}, all")


def _merge_mcp_json(path: Path, name: str, spec: dict[str, Any]) -> Path | None:
    """Set ``mcpServers[name] = spec`` in a JSON config (read-modify-write), backing up first."""
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    backup: Path | None = None
    if path.exists():
        backup = path.with_suffix(path.suffix + ".etchplan-backup")
        backup.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
    servers = data.setdefault("mcpServers", {})
    servers[name] = spec
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return backup


def _append_mcp_toml(path: Path, name: str, block: str) -> tuple[Path | None, bool]:
    """Append a ``[mcp_servers.<name>]`` block to a TOML config if absent.

    Returns ``(backup_path, already_present)``. We append rather than rewrite so an existing
    ``config.toml`` (with unrelated settings) is preserved verbatim.
    """
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    if f"[mcp_servers.{name}]" in text:
        return None, True
    backup: Path | None = None
    if path.exists():
        backup = path.with_suffix(path.suffix + ".etchplan-backup")
        backup.write_text(text, encoding="utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    sep = "" if text == "" or text.endswith("\n\n") else ("\n" if text.endswith("\n") else "\n\n")
    path.write_text(text + sep + block, encoding="utf-8")
    return backup, False


@mcp_app.command("install")
def mcp_install(
    client: Annotated[str, typer.Option(help=f"Client to configure: {' | '.join(MCP_CLIENTS)} | all.")] = "claude-code",
    write: Annotated[bool, typer.Option(help="Actually write the config. Without it, prints exactly what would change (dry run).")] = False,
    name: Annotated[str, typer.Option(help="MCP server name to register.")] = "etchplan",
    registry: Annotated[str | None, typer.Option(help="Bind compiled meta-tool bundles to your tools: 'module:attr' (sets ETCHPLAN_REGISTRY).")] = None,
    command: Annotated[str | None, typer.Option(help="Override the server launch command (default: resolved etchplan-mcp / uvx / python -m).")] = None,
) -> None:
    """Register the etchplan-mcp server with an agent so it can call Etchplan over MCP.

    Writes the standard MCP server entry into the client's config: project ``./.mcp.json`` for Claude
    Code, the user config JSON for Claude Desktop and Cursor, ``~/.codex/config.toml`` for Codex. Dry-run
    by default; pass ``--write`` to apply (an existing config is backed up first). The server needs the
    optional ``mcp`` extra: ``pip install 'etchplan[mcp]'``.
    """
    clients = list(MCP_CLIENTS) if client == "all" else [client]
    for chosen in clients:
        if chosen not in MCP_CLIENTS:
            raise typer.BadParameter(f"client must be one of: {', '.join(MCP_CLIENTS)}, all")
    server_cmd = _resolve_etchplan_mcp(command)
    for chosen in clients:
        fmt, path = _mcp_config_target(chosen)
        if fmt == "json":
            if not write:
                typer.echo(f"[dry run] {chosen}: would set mcpServers.{name} in {path}:")
                typer.echo(json.dumps(mcp_json_config(server_cmd, name, registry), indent=2, sort_keys=True))
                continue
            backup = _merge_mcp_json(path, name, mcp_server_command(server_cmd, registry))
            typer.echo(f"installed MCP server '{name}' for {chosen} -> {path}" + (f" (backup: {backup})" if backup else ""))
        else:  # toml (codex)
            block = mcp_toml_block(server_cmd, name, registry)
            if not write:
                typer.echo(f"[dry run] {chosen}: would append to {path}:")
                typer.echo(block)
                continue
            backup, present = _append_mcp_toml(path, name, block)
            if present:
                typer.echo(f"{chosen}: [mcp_servers.{name}] already present in {path}; left unchanged")
            else:
                typer.echo(f"installed MCP server '{name}' for {chosen} -> {path}" + (f" (backup: {backup})" if backup else ""))
    typer.echo("")
    if write:
        typer.echo(f"server command: {server_cmd}")
        typer.echo("verify it launches:  etchplan-mcp   (needs the mcp extra: pip install 'etchplan[mcp]')")
        typer.echo("then restart your agent so it picks up the new MCP server.")
    else:
        typer.echo("dry run; re-run with --write to apply.")


@mcp_app.command("list")
def mcp_list() -> None:
    """Show the resolved server command and, per client, the config path and whether Etchplan is registered."""
    server_cmd = _resolve_etchplan_mcp()
    typer.echo(f"server command: {server_cmd}\n")
    for chosen in MCP_CLIENTS:
        fmt, path = _mcp_config_target(chosen)
        if not path.exists():
            state = "no config file"
        elif fmt == "json":
            try:
                state = "registered" if "etchplan" in (json.loads(path.read_text(encoding="utf-8")).get("mcpServers") or {}) else "not registered"
            except json.JSONDecodeError:
                state = "unreadable"
        else:
            state = "registered" if "[mcp_servers.etchplan]" in path.read_text(encoding="utf-8", errors="ignore") else "not registered"
        typer.echo(f"  {chosen:<15} {state:<16} {path}")


@app.command("setup")
def setup_command(
    harness: Annotated[str, typer.Argument(help="claude-code | codex | opencode.")] = "claude-code",
    write: Annotated[bool, typer.Option(help="Actually install. Without it, prints exactly what would be written (dry run).")] = False,
    db: Annotated[Path, typer.Option(help="Live-loop SQLite DB the statusline/report/ingest share.")] = STATE_DB,
    serve: Annotated[str | None, typer.Option(help="Also install a live-serve PreToolUse hook for an APPROVED routine: 'plan.json:module:registry_attr' (claude-code/codex).")] = None,
    serve_tool: Annotated[str | None, typer.Option(help="With --serve: only act on this tool name (the PreToolUse matcher). Default '*'.")] = None,
    enforce: Annotated[bool, typer.Option(help="With --serve: enforce (block the tool + serve the answer) instead of advise-only.")] = False,
    status: Annotated[bool, typer.Option(help="Don't install anything, just report whether capture is wired and flowing (same as `etch doctor <harness>`).")] = False,
) -> None:
    """One-time setup that turns capture into a closed loop for a harness (capture + auto-pipeline + report).

    Installs the trace-capture hook PLUS the savings surfaces: a session-end / turn-end auto-pipeline
    (import -> mine -> compile drafts -> report), and where the harness supports it a live statusline
    (Claude Code) or an in-TUI savings toast (opencode). With --serve it also wires a PreToolUse
    live-serve hook for an approved routine (advise-only unless --enforce). Without --write it prints
    exactly what it would do. With --status it installs nothing and just runs the `etch doctor` check."""
    if harness not in {"claude-code", "codex", "opencode"}:
        raise typer.BadParameter("harness must be one of: claude-code, codex, opencode")
    if status:
        typer.echo(_render_doctor(_doctor_report([harness], db)))
        return
    etch_cmd = _resolve_etch()
    db_str = str(db)
    state = state_dir(create=write)
    serve_plan = serve_registry = None
    if serve:
        plan_part, sep, reg_part = serve.partition(":")
        if not sep or ":" not in reg_part:
            raise typer.BadParameter("--serve must be 'plan.json:module:registry_attr'")
        serve_plan, serve_registry = plan_part, reg_part
        if enforce and not serve_tool:
            raise typer.BadParameter("--enforce requires --serve-tool <name> (refusing to enforce-serve on every tool)")
    matcher = serve_tool or "*"

    if harness == "claude-code":
        capture, statusln, sessionend = state / "etch-claude-hook.sh", state / "etch-statusline.sh", state / "etch-claude-sessionend.sh"
        serve_path = (state / "etch-claude-serve.sh") if serve else None
        snippet = claude_setup_settings(str(capture), str(sessionend), str(statusln), serve_script=str(serve_path) if serve_path else None, serve_matcher=matcher)
        if not write:
            typer.echo(f"[dry run] would write: {capture}, {statusln}, {sessionend}" + (f", {serve_path}" if serve_path else ""))
            typer.echo("[dry run] would merge into ~/.claude/settings.json:")
            typer.echo(json.dumps(snippet, indent=2, sort_keys=True))
            _print_setup_followup(harness, db_str)
            return
        _write_script(capture, HOOK_SCRIPT)
        _write_script(statusln, statusline_script(etch_cmd, db_str))
        _write_script(sessionend, claude_sessionend_script(etch_cmd, db_str))
        if serve_path:
            _write_script(serve_path, serve_hook_script(etch_cmd, serve_plan, serve_registry, "claude-code", db_str, enforce, serve_tool))
        backup = _merge_claude_settings(snippet, Path.home() / ".claude" / "settings.json")
        typer.echo(f"installed Claude Code setup (capture + statusline + session-end auto-pipeline{' + serve' if serve else ''}); settings backup: {backup or 'none'}")
        _print_setup_followup(harness, db_str)
        return

    if harness == "codex":
        capture, stop = state / "etch-codex-hook.sh", state / "etch-codex-stop.sh"
        serve_path = (state / "etch-codex-serve.sh") if serve else None
        config = codex_setup_config(str(capture), str(stop), serve_script=str(serve_path) if serve_path else None, serve_matcher=matcher)
        if not write:
            typer.echo(f"[dry run] would write: {capture}, {stop}" + (f", {serve_path}" if serve_path else ""))
            typer.echo("[dry run] would write ~/.codex/hooks.json (or merge a [hooks] table in config.toml):")
            typer.echo(json.dumps(config, indent=2, sort_keys=True))
            _print_setup_followup(harness, db_str)
            return
        _write_script(capture, CODEX_HOOK_SCRIPT)
        _write_script(stop, codex_stop_script(etch_cmd, db_str))
        if serve_path:
            _write_script(serve_path, serve_hook_script(etch_cmd, serve_plan, serve_registry, "codex", db_str, enforce, serve_tool))
        hooks_path = Path.home() / ".codex" / "hooks.json"
        hooks_path.parent.mkdir(parents=True, exist_ok=True)
        existing = json.loads(hooks_path.read_text(encoding="utf-8")) if hooks_path.exists() else {}
        if hooks_path.exists():
            hooks_path.with_suffix(".json.etchplan-backup").write_text(hooks_path.read_text(encoding="utf-8"), encoding="utf-8")
        hooks_path.write_text(json.dumps(_merge_codex_hooks(existing, config), indent=2, sort_keys=True) + "\n", encoding="utf-8")
        typer.echo(f"installed Codex setup into {hooks_path} (PostToolUse capture + Stop auto-pipeline{' + serve' if serve else ''})")
        typer.echo("note: Codex has no custom statusline; the Stop hook writes ~/.etchplan/last-session-report-codex.txt, run `etch report` anytime.")
        typer.echo("note: Codex GATES hooks on trust, a freshly-written hook is Untrusted and silently does NOT run until you")
        typer.echo("      review/trust it via interactive `codex` -> `/hooks`, or pass `--dangerously-bypass-hook-trust` for automation.")
        typer.echo("      (Codex < 0.140 has a bug where that bypass does not persist through `codex exec`; upgrade to 0.140+ for headless.)")
        _print_setup_followup(harness, db_str)
        return

    # opencode
    plugin = state / "etchplan-opencode-plugin.ts"
    serve_cmd = None
    if serve:
        if not serve_tool:
            raise typer.BadParameter("opencode --serve requires --serve-tool <name> (the plugin gates the after-hook on the tool name)")
        parts = [etch_cmd, "serve", f'"{serve_plan}"', "--registry", f'"{serve_registry}"', "--harness", "opencode", "--db", f'"{db_str}"']
        if enforce:
            parts.append("--enforce")
        serve_cmd = " ".join(parts)
    plugin_content = opencode_setup_plugin(etch_cmd, db_str, serve_cmd=serve_cmd, serve_tool=serve_tool)
    if serve:
        mode = "ENFORCE (overwrites the tool result post-execution)" if enforce else "advise (toasts the routine's answer)"
        typer.echo(f"note: opencode live serve wired into the plugin's tool.execute.after for tool '{serve_tool}', {mode}. (before can't substitute; after-overwrite is opencode's only result-replacement path.)", err=True)
    if not write:
        typer.echo(f"[dry run] would write opencode plugin to {plugin} and copy into your opencode plugin dir(s)")
        typer.echo(plugin_content)
        _print_setup_followup(harness, db_str)
        return
    _write_script(plugin, plugin_content)
    copied = []
    for cand in (Path.home() / ".config" / "opencode" / "plugin", Path.home() / ".config" / "opencode" / "plugins"):
        try:
            cand.mkdir(parents=True, exist_ok=True)
            (cand / "etchplan.ts").write_text(plugin_content, encoding="utf-8")
            copied.append(str(cand))
        except OSError:
            pass
    typer.echo(f"wrote opencode plugin to {plugin}; installed into: {copied or 'none (copy it manually)'}")
    typer.echo("note: opencode plugin dir name varies by version (plugin vs plugins), we wrote both; verify against your build.")
    _print_setup_followup(harness, db_str)


def _read_stdin_event() -> dict[str, Any]:
    """Read a hook event JSON object from stdin; return {} on empty/invalid input."""
    import sys

    if sys.stdin.isatty():
        return {}
    data = sys.stdin.read()
    if not data.strip():
        return {}
    try:
        obj = json.loads(data)
    except json.JSONDecodeError:
        return {}
    return obj if isinstance(obj, dict) else {}


def _extract_event(event: dict[str, Any], harness: str) -> tuple[dict[str, Any], str | None, str | None]:
    """Pull (routine inputs, tool name, session id) from a harness hook event.

    The routine's inputs come from the intercepted tool call's arguments (``tool_input`` for
    Claude Code / Codex PreToolUse, ``args`` for an opencode tool.execute event)."""
    if harness == "opencode":
        inputs = event.get("args") or (event.get("output") or {}).get("args") or {}
        return (inputs if isinstance(inputs, dict) else {}, event.get("tool"), event.get("sessionID") or event.get("session_id"))
    inputs = event.get("tool_input") or {}  # claude-code / codex share the PreToolUse shape
    return (inputs if isinstance(inputs, dict) else {}, event.get("tool_name"), event.get("session_id"))


def _serve_message(result: dict[str, Any], plan: ExecutionPlan, enforced: bool) -> str:
    """Compose the message handed to the model, the routine's answer."""
    detail = result.get("response") or json.dumps(result.get("structured"), sort_keys=True)
    verb = "served this from" if enforced else "has a precomputed answer from"
    return f"Etchplan {verb} the approved routine '{plan.metadata.plan_id}': {detail}"


def _emit_decision(harness: str, decision: str, message: str = "") -> None:
    """Emit the harness-specific hook decision on stdout (exit 0).

    ``decision``: 'serve' (block the tool + hand over the answer), 'advise' (inject the answer as
    context; the tool still runs), or 'passthrough' (do nothing). Claude Code and Codex share the
    PreToolUse output schema; opencode gets a small JSON its plugin acts on."""
    if harness == "opencode":
        typer.echo(json.dumps({"action": decision, "message": message}, sort_keys=True))
        return
    if decision == "serve":
        out: dict[str, Any] = {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": message}}
    elif decision == "advise":
        out = {"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": message}}
    else:
        out = {}
    typer.echo(json.dumps(out, sort_keys=True))


@app.command("serve")
def serve_command(
    plan_path: Annotated[Path, typer.Argument(help="Approved ExecutionPlan to serve when its trigger fires.")],
    registry: Annotated[str, typer.Option(help="'module:attr' Registry (or zero-arg factory) binding the routine's tools.")],
    fallback: Annotated[str | None, typer.Option(help="Optional 'module:attr' original-agent callable for guard/error fallback.")] = None,
    harness: Annotated[str, typer.Option(help="claude-code | codex | opencode (selects the hook I/O contract).")] = "claude-code",
    db: Annotated[Path, typer.Option(help="SQLite database path (default: the ~/.etchplan live-loop DB).")] = STATE_DB,
    enforce: Annotated[bool, typer.Option(help="Actually serve: BLOCK the tool and hand the model the routine's answer (records a realized saving). Default advises only (injects a hint; the tool still runs; records the potential).")] = False,
    match_tool: Annotated[str | None, typer.Option(help="Only act when the event's tool name equals this (a guard atop the harness matcher).")] = None,
    input: Annotated[Path | None, typer.Option(help="Explicit routine inputs JSON; default reads the hook event from stdin.")] = None,
) -> None:
    """Hook-driven live serving of an APPROVED routine (the live-serve path).

    Reads a harness hook event on stdin; if the approved routine applies it either ADVISES (default,     injects the routine's answer as context, the tool still runs, records the potential) or ENFORCES
    (--enforce, blocks the tool and hands the model the answer, records a realized saving). HONEST
    LIMITATION (verified against each harness's docs): no harness lets a pre-hook inject a *synthetic
    tool result*, so enforcement is "block + tell the model the answer", not transparent
    substitution; opencode enforcement happens in the plugin via tool.execute.after. Only APPROVED
    routines act (drafts pass through), the approve-to-trust gate."""
    plan = read_plan(plan_path)
    if input is not None:
        inputs, tool_name, session = json.loads(input.read_text(encoding="utf-8")), None, None
    else:
        inputs, tool_name, session = _extract_event(_read_stdin_event(), harness)
    if match_tool and tool_name and tool_name != match_tool:
        _emit_decision(harness, "passthrough")
        return
    registry_obj = _load_obj(registry)
    registry_obj = registry_obj() if callable(registry_obj) else registry_obj
    fallback_agent = _load_obj(fallback) if fallback else None
    if enforce:
        repo = open_repo(db)
        try:
            executor = PlanExecutor(plan, registry=registry_obj, fallback_agent=fallback_agent, repository=repo, require_approval=True, harness=harness, session_id=session)
            result = executor.run(inputs)
        finally:
            repo.close()
        _emit_decision(harness, "serve" if result.get("status") == "success" else "passthrough", _serve_message(result, plan, enforced=True))
        return
    # advise-only: compute the answer (no repo -> no realized serve recorded), tally the potential, hint the model.
    executor = PlanExecutor(plan, registry=registry_obj, fallback_agent=fallback_agent, require_approval=True, harness=harness, session_id=session)
    result = executor.run(inputs)
    if result.get("status") == "success":
        repo = open_repo(db)
        try:
            repo.record_run_savings(compute_saving(plan, executor.stats, served="advisory", harness=harness, session_id=session))
        finally:
            repo.close()
        _emit_decision(harness, "advise", _serve_message(result, plan, enforced=False))
    else:
        _emit_decision(harness, "passthrough")


if __name__ == "__main__":
    app()
