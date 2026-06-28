"""Setup/ingest/serve: `etch setup` (per-harness install assets), `etch ingest` (auto-pipeline),
and `etch serve` (hook-driven live serving, advise/enforce, harness decision shapes).

Grounded in the verified harness contracts: capture on PostToolUse (not Pre), Claude statusLine,
Codex PascalCase + Stop, opencode plugin + toast, and the honest limit that no pre-hook can inject
a synthetic tool result (advise = additionalContext; enforce = deny + answer)."""

from __future__ import annotations

import json
from pathlib import Path

from etchplan_cli.main import (
    _extract_event,
    _load_obj,
    _merge_claude_settings,
    _merge_codex_hooks,
    ingest_command,
    serve_command,
    setup_command,
)
from etchplan_compiler.serializer import write_plan_json
from etchplan_ingest.setup_assets import (
    claude_sessionend_script,
    claude_setup_settings,
    codex_setup_config,
    codex_stop_script,
    opencode_setup_plugin,
    statusline_script,
)
from etchplan_store.repository import Repository


def _approved_plan(tmp_path: Path, approved: bool = True) -> Path:
    plan = _load_obj("examples.byo.my_tools:build_plan")()  # loader puts cwd on sys.path
    plan.metadata.approval_status = "approved" if approved else "draft"
    path = tmp_path / "plan.json"
    write_plan_json(plan, path)
    return path


# --- setup assets (pure templating) -----------------------------------------


def test_claude_setup_settings_capture_on_post_not_pre() -> None:
    """Capture wires PostToolUse/SessionStart/SessionEnd + statusLine; NO PreToolUse without serve."""
    snip = claude_setup_settings("/cap.sh", "/end.sh", "/status.sh")
    hooks = snip["hooks"]
    assert "PreToolUse" not in hooks  # capture records COMPLETED calls; Pre is only for serving
    assert hooks["PostToolUse"][0]["matcher"] == "*"
    assert hooks["PostToolUse"][0]["hooks"][0]["command"] == "/cap.sh"
    assert [h["hooks"][0]["command"] for h in hooks["SessionEnd"]] == ["/cap.sh", "/end.sh"]
    assert snip["statusLine"] == {"type": "command", "command": "/status.sh", "padding": 1}


def test_claude_setup_settings_adds_pretooluse_when_serving() -> None:
    """With a serve script, PreToolUse is added with the given matcher."""
    snip = claude_setup_settings("/cap.sh", "/end.sh", "/status.sh", serve_script="/serve.sh", serve_matcher="my_tool")
    pre = snip["hooks"]["PreToolUse"]
    assert pre[0]["matcher"] == "my_tool" and pre[0]["hooks"][0]["command"] == "/serve.sh"


def test_codex_setup_config_pascalcase_and_stop_pipeline() -> None:
    """Codex config uses PascalCase events; Stop carries capture + the auto-pipeline; Pre only with serve."""
    cfg = codex_setup_config("/cap.sh", "/stop.sh")["hooks"]
    assert set(cfg) == {"PostToolUse", "SessionStart", "Stop"}
    assert [h["hooks"][0]["command"] for h in cfg["Stop"]] == ["/cap.sh", "/stop.sh"]
    cfg2 = codex_setup_config("/cap.sh", "/stop.sh", serve_script="/serve.sh", serve_matcher="t")["hooks"]
    assert cfg2["PreToolUse"][0]["matcher"] == "t"


def test_script_assets_contain_command_db_and_subcommand() -> None:
    """Generated shell scripts invoke the resolved etch command against the live-loop DB."""
    assert 'report --db "/db.sqlite" --format statusline' in statusline_script("/bin/etch", "/db.sqlite")
    assert "ingest --harness claude-code" in claude_sessionend_script("/bin/etch", "/db.sqlite")
    assert "format notify --open" in claude_sessionend_script("/bin/etch", "/db.sqlite")
    assert "ingest --harness codex" in codex_stop_script("/bin/etch", "/db.sqlite")


def test_opencode_plugin_has_capture_autopipeline_and_toast() -> None:
    """The opencode plugin captures, auto-ingests on idle via `sh -c`, and toasts (both showToast shapes)."""
    ts = opencode_setup_plugin("/bin/etch", "/db.sqlite")
    assert "EtchplanCapture" in ts and "tool.execute.after" in ts and "session.idle" in ts
    assert "showToast" in ts and "body:" in ts  # nested shape...
    assert ts.count("showToast") >= 2  # ...and the flat fallback
    assert "sh -c ${INGEST}" in ts and "ingest --harness opencode" in ts
    assert "SERVE_TOOL" not in ts  # no serve wiring unless configured


def test_opencode_plugin_enforce_wiring() -> None:
    """With serve configured, the plugin wires live serving into tool.execute.after (the only substitution path)."""
    ts = opencode_setup_plugin(
        "/bin/etch", "/db.sqlite",
        serve_cmd='/bin/etch serve "p.json" --registry m:r --harness opencode --db "/db.sqlite" --enforce',
        serve_tool="weather_lookup",
    )
    assert "const SERVE_TOOL = 'weather_lookup'" in ts
    assert "input?.tool === SERVE_TOOL" in ts  # gated on the trigger tool
    assert "output.output = d.message" in ts  # enforce: after-overwrite replaces the result
    assert 'd.action === "advise"' in ts  # advise: toast the hint
    assert "echo ${ev} | sh -c ${SERVE_CMD}" in ts  # consults etch serve over the event


# --- settings merge helpers --------------------------------------------------


def test_merge_claude_settings_idempotent_with_backup(tmp_path) -> None:
    """Merging is idempotent (no duplicate hook entries) and backs up an existing settings file."""
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps({"hooks": {"PostToolUse": []}, "other": 1}), encoding="utf-8")
    snip = claude_setup_settings("/cap.sh", "/end.sh", "/status.sh")
    backup = _merge_claude_settings(snip, settings)
    assert backup is not None and backup.exists()  # existing file backed up
    _merge_claude_settings(snip, settings)  # second merge must not duplicate
    data = json.loads(settings.read_text())
    assert len(data["hooks"]["PostToolUse"]) == 1
    assert len(data["hooks"]["SessionEnd"]) == 2
    assert data["statusLine"]["command"] == "/status.sh"
    assert data["other"] == 1  # untouched keys preserved


def test_merge_codex_hooks_idempotent(tmp_path) -> None:
    cfg = codex_setup_config("/cap.sh", "/stop.sh")
    merged = _merge_codex_hooks({}, cfg)
    merged = _merge_codex_hooks(merged, cfg)
    assert len(merged["hooks"]["Stop"]) == 2 and len(merged["hooks"]["PostToolUse"]) == 1


# --- setup command (dry run only, never touches the real home) --------------


def test_setup_dry_run_each_harness(capsys) -> None:
    """`etch setup <harness>` (no --write) prints the plan without touching the filesystem."""
    setup_command(harness="claude-code", write=False, db=Path("/tmp/x.sqlite"), serve=None, serve_tool=None, enforce=False)
    assert "statusLine" in capsys.readouterr().out
    setup_command(harness="codex", write=False, db=Path("/tmp/x.sqlite"), serve=None, serve_tool=None, enforce=False)
    assert "Stop" in capsys.readouterr().out
    setup_command(harness="opencode", write=False, db=Path("/tmp/x.sqlite"), serve=None, serve_tool=None, enforce=False)
    assert "EtchplanCapture" in capsys.readouterr().out


# --- serve: event extraction + decisions ------------------------------------


def test_extract_event_per_harness() -> None:
    claude = {"tool_name": "T", "tool_input": {"city": "London"}, "session_id": "s1"}
    assert _extract_event(claude, "claude-code") == ({"city": "London"}, "T", "s1")
    oc = {"tool": "T", "args": {"city": "Cairo"}, "sessionID": "o1"}
    assert _extract_event(oc, "opencode") == ({"city": "Cairo"}, "T", "o1")


def test_serve_advise_records_potential_and_injects_context(tmp_path, capsys) -> None:
    """Advise (default): emits additionalContext (no block) and records an advisory potential row."""
    plan_path = _approved_plan(tmp_path)
    inputs = tmp_path / "in.json"
    inputs.write_text(json.dumps({"city": "London"}), encoding="utf-8")
    db = tmp_path / "serve.sqlite"
    serve_command(plan_path, registry="examples.byo.my_tools:build_registry", fallback=None, harness="claude-code", db=db, enforce=False, match_tool=None, input=inputs)
    out = json.loads(capsys.readouterr().out)
    assert "additionalContext" in out["hookSpecificOutput"]
    assert "permissionDecision" not in out["hookSpecificOutput"]  # advise never blocks
    repo = Repository(db)
    try:
        totals = repo.savings_totals()
    finally:
        repo.close()
    assert totals["advisory_serves"] == 1 and totals["routine_serves"] == 0
    assert totals["potential_cost_usd"] == 0.012


def test_serve_enforce_blocks_and_records_realized(tmp_path, capsys) -> None:
    """Enforce: emits a deny decision carrying the answer and records a realized routine serve."""
    plan_path = _approved_plan(tmp_path)
    inputs = tmp_path / "in.json"
    inputs.write_text(json.dumps({"city": "London"}), encoding="utf-8")
    db = tmp_path / "serve.sqlite"
    serve_command(plan_path, registry="examples.byo.my_tools:build_registry", fallback=None, harness="claude-code", db=db, enforce=True, match_tool=None, input=inputs)
    out = json.loads(capsys.readouterr().out)
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert "plan_byo_weather" in out["hookSpecificOutput"]["permissionDecisionReason"]
    repo = Repository(db)
    try:
        totals = repo.savings_totals()
    finally:
        repo.close()
    assert totals["routine_serves"] == 1 and totals["cost_saved_usd"] == 0.012


def test_serve_draft_passes_through(tmp_path, capsys) -> None:
    """An unapproved (draft) routine never serves or advises, passthrough, no ledger rows."""
    plan_path = _approved_plan(tmp_path, approved=False)
    inputs = tmp_path / "in.json"
    inputs.write_text(json.dumps({"city": "London"}), encoding="utf-8")
    db = tmp_path / "serve.sqlite"
    serve_command(plan_path, registry="examples.byo.my_tools:build_registry", fallback=None, harness="claude-code", db=db, enforce=True, match_tool=None, input=inputs)
    assert json.loads(capsys.readouterr().out) == {}  # passthrough
    repo = Repository(db)
    try:
        assert repo.savings_totals()["routine_serves"] == 0
    finally:
        repo.close()


def test_serve_opencode_decision_shape(tmp_path, capsys) -> None:
    """opencode serve emits an {action,...} JSON its plugin consumes (etch can't touch the TUI)."""
    plan_path = _approved_plan(tmp_path)
    inputs = tmp_path / "in.json"
    inputs.write_text(json.dumps({"city": "Cairo"}), encoding="utf-8")
    serve_command(plan_path, registry="examples.byo.my_tools:build_registry", fallback=None, harness="opencode", db=tmp_path / "s.sqlite", enforce=True, match_tool=None, input=inputs)
    out = json.loads(capsys.readouterr().out)
    assert out["action"] == "serve" and "plan_byo_weather" in out["message"]


# --- ingest auto-pipeline ----------------------------------------------------


def _claude_capture(path: Path, sessions: int = 4) -> Path:
    """Synthesize a Claude Code capture of repeated free-text coding tool calls."""
    lines = []
    for i in range(sessions):
        sid = f"sess{i}"
        ts = f"2026-06-19T08:0{i}"
        lines.append({"session_id": sid, "hook_event_name": "SessionStart", "etchplan_ts": f"{ts}:00+00:00"})
        lines.append({"session_id": sid, "hook_event_name": "PostToolUse", "tool_name": "Edit", "tool_input": {"file_path": "/a", "old_string": "x", "new_string": "y"}, "tool_response": "ok", "etchplan_ts": f"{ts}:01+00:00"})
        lines.append({"session_id": sid, "hook_event_name": "PostToolUse", "tool_name": "Bash", "tool_input": {"command": "pytest"}, "tool_response": "pass", "etchplan_ts": f"{ts}:02+00:00"})
        lines.append({"session_id": sid, "hook_event_name": "PostToolUse", "tool_name": "Write", "tool_input": {"file_path": "/b", "content": "z"}, "tool_response": "ok", "etchplan_ts": f"{ts}:03+00:00"})
        lines.append({"session_id": sid, "hook_event_name": "SessionEnd", "etchplan_ts": f"{ts}:04+00:00"})
    path.write_text("\n".join(json.dumps(line) for line in lines), encoding="utf-8")
    return path


def test_ingest_mines_but_honestly_refuses_freetext_coding(tmp_path, capsys) -> None:
    """The auto-pipeline imports + mines real coding churn, but compile correctly REFUSES it (NS3)."""
    capture = _claude_capture(tmp_path / "cap.jsonl")
    ingest_command(harness="claude-code", db=tmp_path / "i.sqlite", events=capture, min_support=2, min_compile_support=2, report_format="none")
    summary = json.loads(capsys.readouterr().out)
    assert summary["traces_imported"] == 4
    assert summary["patterns_mined"] > 0
    assert summary["compiled_drafts"] == []  # all mutating, non-idempotent free-text -> refused
    assert len(summary["refused"]) > 0


def test_ingest_no_capture_file_is_clean(tmp_path, capsys) -> None:
    ingest_command(harness="codex", db=tmp_path / "i.sqlite", events=tmp_path / "missing.jsonl", min_support=2, min_compile_support=3, report_format="none")
    assert json.loads(capsys.readouterr().out)["status"] == "no_capture_file"
