# SPDX-License-Identifier: Apache-2.0
"""Meta-tool boundary detection: data-flow-connected sub-sequences of a mined pattern."""

from __future__ import annotations

from pathlib import Path

import pytest
from etchplan_actions.sandbox_refund import SandboxRefundTools, load_default_state
from etchplan_cli.main import _compute_yield, import_jsonl, open_repo
from etchplan_compiler.meta_tools import compile_meta_tool, detect_meta_tool_spans
from etchplan_compiler.planner import PlanSynthesisError, compile_pattern
from etchplan_compiler.serializer import write_plan_json
from etchplan_core.schemas.pattern import Pattern, PatternStep
from etchplan_miner.sequence_mining import mine_patterns
from etchplan_runtime.executor import PlanExecutor


def _step(name: str, bindings: dict[str, str], args: dict | None = None, mutating: bool = False) -> PatternStep:
    return PatternStep(
        position=0, fingerprint="f", event_kind="tool_call", name=name, canonical_action=name,
        is_mutating=mutating, args_template=args if args is not None else {k: "x" for k in bindings}, arg_bindings=bindings,
    )


def _pattern(steps: list[PatternStep]) -> Pattern:
    return Pattern(
        pattern_id="p", workflow_hint="w", steps=steps, support=5, trace_ids=["t"],
        success_rate=1.0, avg_cost_usd=0.0, avg_latency_ms=0.0, avg_tool_calls=0.0, avg_llm_calls=0.0,
    )


def test_detects_a_data_flow_connected_chain() -> None:
    """A chain where each step consumes the prior step's output is one span with internal flows."""
    pattern = _pattern([_step("a", {}), _step("b", {"x": "flow:0:out"}), _step("c", {"y": "flow:1:out"})])
    spans = detect_meta_tool_spans(pattern)
    assert len(spans) == 1
    assert spans[0]["n_steps"] == 3
    assert spans[0]["internal_flows"] == 2  # b←a and c←b
    assert spans[0]["start"] == "a" and spans[0]["end"] == "c"


def test_no_span_without_internal_data_flow() -> None:
    """Steps bound only to constants/ambient inputs are not a bundleable meta-tool."""
    pattern = _pattern([_step("a", {}), _step("b", {"x": "const:1"}), _step("c", {"y": "ambient:z"})])
    assert detect_meta_tool_spans(pattern) == []


def test_span_flags_mutation_and_counts_params() -> None:
    """A span reports a contained mutation and counts caller-supplied params (free-text args)."""
    pattern = _pattern([
        _step("lookup", {}),
        _step("charge", {"id": "flow:0:out"}, args={"id": "x", "memo": "free text"}, mutating=True),
    ])
    spans = detect_meta_tool_spans(pattern)
    assert len(spans) == 1
    assert spans[0]["has_mutation"] is True
    assert spans[0]["internal_flows"] == 1
    assert spans[0]["params"] >= 1  # `memo` is unbound free text -> the caller supplies it


def test_bridges_a_fully_bound_step() -> None:
    """A fully-bound step with no flow is bridged when a later step reconnects to the span."""
    pattern = _pattern([
        _step("produce", {}),
        _step("bridge", {"x": "const:1"}),       # no flow, but fully bound -> bridgeable
        _step("consume", {"y": "flow:0:out"}),   # reconnects to step 0 across the bridge
    ])
    spans = detect_meta_tool_spans(pattern)
    assert len(spans) == 1
    assert spans[0]["n_steps"] == 3
    assert spans[0]["start"] == "produce" and spans[0]["end"] == "consume"


def test_unbound_unconnected_step_is_a_hard_boundary() -> None:
    """A step that neither consumes an in-span output nor is fully bound stops the span."""
    pattern = _pattern([
        _step("a", {}),
        _step("b", {"x": "flow:0:out"}),                  # joins -> [a, b]
        _step("glue", {}, args={"note": "free text"}),    # no flow, unbound 'note' -> hard boundary
        _step("c", {"y": "flow:1:out"}),                  # would flow from b, but severed by 'glue'
    ])
    spans = detect_meta_tool_spans(pattern)
    assert len(spans) == 1
    assert spans[0]["start"] == "a" and spans[0]["end"] == "b"
    assert spans[0]["n_steps"] == 2


def test_yield_surfaces_meta_tools_in_refused_workflows(tmp_path: Path) -> None:
    """`etch yield` reports meta-tool spans inside workflows that refuse to fully compile."""
    db = tmp_path / "db.sqlite"
    import_jsonl(Path("examples/toy_refund_agent/traces.jsonl"), db)
    repo = open_repo(db)
    try:
        patterns = mine_patterns(repo.list_traces(), min_support=5)
    finally:
        repo.close()
    report = _compute_yield(patterns, min_compile_support=3)
    assert report["refused"] >= 1  # the free-text variants refuse
    assert report["meta_tool_spans"] >= 1  # ...but contain bundleable data-flow sub-sequences
    assert report["meta_tool_steps"] >= 2


def _best_meta_tool_from_toy(tmp_path: Path):
    """Mine the toy and return the best compilable (plan, signature), or None."""
    db = tmp_path / "db.sqlite"
    import_jsonl(Path("examples/toy_refund_agent/traces.jsonl"), db)
    repo = open_repo(db)
    try:
        patterns = mine_patterns(repo.list_traces(), min_support=5)
    finally:
        repo.close()
    best = None
    for pattern in patterns:
        try:
            compile_pattern(pattern)
            continue  # fully compilable -> a full routine, not the meta-tool case
        except (PlanSynthesisError, ValueError):
            pass
        for span in detect_meta_tool_spans(pattern):
            try:
                plan, signature = compile_meta_tool(pattern, span["start_index"], span["end_index"])
            except (PlanSynthesisError, ValueError):
                continue
            score = (span["internal_flows"], span["n_steps"])
            if best is None or score > best[0]:
                best = (score, plan, signature)
    return best


def test_compile_meta_tool_runs_end_to_end(tmp_path: Path) -> None:
    """A compiled meta-tool runs deterministically and returns its terminal step's output."""
    best = _best_meta_tool_from_toy(tmp_path)
    assert best is not None
    _, plan, signature = best
    assert signature["n_steps"] >= 2
    assert "customer_id" in signature["params"]  # an out-of-span value promoted to a caller input
    inputs = {key: ("cust_eligible" if "customer" in key else "Please refund ord_eligible") for key in plan.inputs["schema"]["required"]}
    result = PlanExecutor(plan, SandboxRefundTools(load_default_state())).run(inputs)
    assert result["status"] == "success"
    assert result["structured"]  # terminal output surfaced, not empty


def test_mcp_run_meta_tool_executes_a_written_plan(tmp_path: Path) -> None:
    """The etchplan_run_meta_tool MCP tool runs a written meta-tool plan and returns its result."""
    from etchplan_mcp import tools as mcp_tools

    best = _best_meta_tool_from_toy(tmp_path)
    assert best is not None
    _, plan, _ = best
    plan_path = tmp_path / "meta_tool.json"
    write_plan_json(plan, plan_path)
    inputs = {key: ("cust_eligible" if "customer" in key else "x") for key in plan.inputs["schema"]["required"]}
    out = mcp_tools.run_meta_tool(str(plan_path), inputs)
    assert out["status"] == "success"
    assert out["structured"]


def test_mcp_discovery_lists_registered_meta_tools(tmp_path: Path) -> None:
    """A plan dropped in the registry dir is discovered, named, and described for the agent to call."""
    from etchplan_mcp import tools as mcp_tools

    best = _best_meta_tool_from_toy(tmp_path)
    assert best is not None
    _, plan, signature = best
    registry = tmp_path / "meta_tools"
    registry.mkdir()
    write_plan_json(plan, registry / f"{plan.metadata.plan_id}.json")

    discovered = mcp_tools.discover_meta_tools(registry_dir=str(registry))
    assert len(discovered) == 1
    descriptor = discovered[0]
    assert descriptor["plan_id"] == plan.metadata.plan_id
    assert descriptor["tool_name"] and " " not in descriptor["tool_name"]  # usable as an MCP tool name
    assert descriptor["bundles"] == signature["bundles"]
    assert isinstance(descriptor["params"], list)
    assert descriptor["bundles"][0] in descriptor["description"]  # description names the bundled steps
    listed = mcp_tools.list_meta_tools(registry_dir=str(registry))
    assert listed[0]["plan_id"] == plan.metadata.plan_id
    assert "approval_status" in listed[0]


def test_mcp_discovery_empty_when_no_registry(tmp_path: Path) -> None:
    """Discovery over a missing registry dir is empty, not an error (server starts cleanly)."""
    from etchplan_mcp import tools as mcp_tools

    assert mcp_tools.discover_meta_tools(registry_dir=str(tmp_path / "absent")) == []


def test_mcp_server_registers_meta_tool_exposing_only_inputs(tmp_path: Path, monkeypatch) -> None:
    """build_server() registers each compiled meta-tool as its own tool exposing ONLY `inputs`.

    path/registry are captured in the closure, never as parameters, so an agent cannot redirect the
    tool at an arbitrary plan file on disk. Skipped when the optional ``mcp`` extra isn't installed.
    """
    pytest.importorskip("mcp.server.fastmcp")
    from etchplan_mcp import server
    from etchplan_mcp import tools as mcp_tools

    best = _best_meta_tool_from_toy(tmp_path)
    assert best is not None
    _, plan, _ = best
    registry = tmp_path / "meta_tools"
    registry.mkdir()
    write_plan_json(plan, registry / f"{plan.metadata.plan_id}.json")

    original = mcp_tools.discover_meta_tools
    monkeypatch.setattr(mcp_tools, "discover_meta_tools", lambda registry_dir=None: original(registry_dir=str(registry)))

    built = server.build_server()
    bundle_tools = [name for name in built._tool_manager._tools if name.startswith("etchplan_mt_")]
    assert bundle_tools, "a compiled meta-tool should be registered as its own MCP tool"
    exposed = list(built._tool_manager._tools[bundle_tools[0]].parameters.get("properties", {}))
    assert exposed == ["inputs"], f"only `inputs` may be agent-settable, got {exposed}"


def test_select_meta_tool_holds_back_mutations(monkeypatch) -> None:
    """The selector skips a bundle that issues a live mutation unless mutations are explicitly allowed."""
    import etchplan_cli.main as cli_main

    # Stub plan synthesis (covered by the toy end-to-end test) so this isolates the mutation gate;
    # span detection stays real.
    monkeypatch.setattr(cli_main, "compile_meta_tool", lambda pattern, start, end: (object(), {"bundles": ["x"], "n_steps": end - start + 1, "params": []}))
    # Won't fully compile (free-text tail), but has one data-flow span [0,1] that issues a mutation.
    pattern = _pattern([
        _step("produce", {}),
        _step("charge", {"id": "flow:0:out"}, args={"id": "x", "memo": "free text"}, mutating=True),
        _step("note", {}, args={"txt": "free text"}),
    ])
    assert cli_main._select_meta_tool([pattern], allow_mutation=False) is None  # held back by default
    assert cli_main._select_meta_tool([pattern], allow_mutation=True) is not None  # explicitly allowed


def test_compile_meta_tool_cli_registers_bundle(tmp_path: Path, monkeypatch) -> None:
    """`etch compile meta-tool` writes the plan and registers it in the meta-tool dir for the MCP server."""
    import etchplan_cli.main as cli_main
    from etchplan_cli.main import app
    from typer.testing import CliRunner

    registry = tmp_path / "meta_tools"

    def _registry_dir(create: bool = False) -> Path:
        if create:
            registry.mkdir(parents=True, exist_ok=True)
        return registry

    monkeypatch.setattr(cli_main, "meta_tools_dir", _registry_dir)  # don't touch the real ~/.etchplan

    db = tmp_path / "db.sqlite"
    import_jsonl(Path("examples/toy_refund_agent/traces.jsonl"), db)
    repo = open_repo(db)
    try:
        for pattern in mine_patterns(repo.list_traces(), min_support=5):
            repo.upsert_pattern(pattern)
    finally:
        repo.close()
    out_plan = tmp_path / "mt.json"
    result = CliRunner().invoke(app, ["compile", "meta-tool", "--db", str(db), "--out", str(out_plan), "--min-support", "5"])
    assert result.exit_code == 0, result.output
    assert out_plan.exists()
    assert list(registry.glob("*.json")), "the compiled bundle should be registered for the MCP server to expose"
    assert "value-varying" in result.output  # the echo reports the chosen bundle's flow quality
