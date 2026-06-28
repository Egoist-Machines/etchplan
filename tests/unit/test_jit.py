# SPDX-License-Identifier: Apache-2.0
"""Per-task JIT productization: validated-plan cache + `etch jit run` (generate → validate → run | fall back)."""

from __future__ import annotations

import json
from pathlib import Path

from etchplan_actions.refund_functions import build_refund_registry
from etchplan_actions.sandbox_refund import SandboxRefundTools, load_default_state
from etchplan_cli.main import _select_meta_tool, import_jsonl, open_repo
from etchplan_compiler.per_task_jit import (
    JitCache,
    ToolCatalog,
    ToolCatalogEntry,
    catalog_signature,
    compile_per_task_cached,
    execute_per_task_cached,
    jit_cache_key,
)
from etchplan_core.schemas.plan import iter_nodes_preorder
from etchplan_miner.sequence_mining import mine_patterns


def _toy_plan_and_catalog(tmp_path: Path):
    """A real compiled meta-tool plan from the toy + a catalog covering exactly its (read-only) tools."""
    db = tmp_path / "db.sqlite"
    import_jsonl(Path("examples/toy_refund_agent/traces.jsonl"), db)
    repo = open_repo(db)
    try:
        patterns = mine_patterns(repo.list_traces(), min_support=5)
    finally:
        repo.close()
    selected = _select_meta_tool(patterns)
    assert selected is not None
    plan, _signature, _hint = selected
    used = sorted({node.tool for node in iter_nodes_preorder(plan.nodes) if node.type == "tool.call" and node.tool})
    catalog = ToolCatalog([ToolCatalogEntry(name=name, mutability="read_only") for name in used])
    return plan, catalog


def _demo_registry():
    """A bound Registry over the sandbox refund tools (what execute_per_task_cached's registry expects)."""
    return build_refund_registry(SandboxRefundTools(load_default_state()))


def test_cache_key_is_catalog_sensitive_and_whitespace_normalized() -> None:
    """The key changes when the catalog changes, but ignores incidental whitespace in the task text."""
    read_only = ToolCatalog([ToolCatalogEntry(name="a", mutability="read_only")])
    live = ToolCatalog([ToolCatalogEntry(name="a", mutability="live")])
    assert jit_cache_key("do a thing", read_only) != jit_cache_key("do a thing", live)
    assert jit_cache_key("do a thing", read_only) == jit_cache_key("  do   a thing ", read_only)
    assert catalog_signature(read_only) != catalog_signature(live)


def test_cache_hit_skips_the_generator(tmp_path: Path) -> None:
    """A second compile of the same (task, catalog) loads the validated plan and never calls the generator."""
    plan, catalog = _toy_plan_and_catalog(tmp_path)
    calls: list[str] = []

    def generator(instruction: str, _catalog: ToolCatalog):
        calls.append(instruction)
        return plan

    cache = JitCache(directory=tmp_path / "jit")
    first = compile_per_task_cached("refund the customer", catalog, generator, cache=cache)
    assert first["accepted"] and first["cached"] is False
    second = compile_per_task_cached("refund the customer", catalog, generator, cache=cache)
    assert second["accepted"] and second["cached"] is True
    assert len(calls) == 1  # the generator ran once; the repeat task was served from cache


def test_no_cache_always_regenerates(tmp_path: Path) -> None:
    """With caching disabled the generator runs every time (no plan is stored or reused)."""
    plan, catalog = _toy_plan_and_catalog(tmp_path)
    calls: list[str] = []

    def generator(instruction: str, _catalog: ToolCatalog):
        calls.append(instruction)
        return plan

    cache = JitCache(directory=tmp_path / "jit")
    compile_per_task_cached("t", catalog, generator, cache=cache, use_cache=False)
    compile_per_task_cached("t", catalog, generator, cache=cache, use_cache=False)
    assert len(calls) == 2
    assert not (tmp_path / "jit").exists()  # nothing persisted


def test_out_of_catalog_plan_is_rejected_and_falls_back(tmp_path: Path) -> None:
    """A generated plan that calls a tool outside the catalog is rejected; control routes to fallback."""
    plan, _catalog = _toy_plan_and_catalog(tmp_path)
    empty = ToolCatalog([])  # the plan's tools are now all out-of-catalog

    out = execute_per_task_cached(
        "t", {}, empty, lambda _i, _c: plan, _demo_registry(),
        cache=None, fallback_agent=lambda inputs, reason: {"served": "agent", "reason": reason},
    )
    assert out["status"] == "fallback"
    assert any("out_of_catalog" in rejection for rejection in out["rejections"])
    assert out["agent_result"]["served"] == "agent"
    assert out["jit"]["cached"] is False


def test_declined_generation_falls_back(tmp_path: Path) -> None:
    """When the generator declines (returns None), the task falls back rather than executing nothing."""
    _plan, catalog = _toy_plan_and_catalog(tmp_path)
    out = execute_per_task_cached(
        "t", {}, catalog, lambda _i, _c: None, _demo_registry(),
        cache=None, fallback_agent=lambda inputs, reason: {"served": "agent", "reason": reason},
    )
    assert out["status"] == "fallback"
    assert "generator_declined" in out["rejections"]


def test_accepted_plan_executes_and_is_cached(tmp_path: Path) -> None:
    """An accepted plan executes deterministically; a second identical run is served from cache."""
    plan, catalog = _toy_plan_and_catalog(tmp_path)
    inputs = {key: ("cust_eligible" if "customer" in key else "Please refund ord_eligible") for key in plan.inputs["schema"]["required"]}
    cache = JitCache(directory=tmp_path / "jit")

    first = execute_per_task_cached("refund task", inputs, catalog, lambda _i, _c: plan, _demo_registry(), cache=cache)
    assert first["status"] == "success" and first["jit"]["cached"] is False
    second = execute_per_task_cached("refund task", inputs, catalog, lambda _i, _c: plan, _demo_registry(), cache=cache)
    assert second["status"] == "success" and second["jit"]["cached"] is True


_GENERATOR_MODULE = """
import os
from pathlib import Path

from etchplan_compiler.serializer import read_plan

def generator(instruction, catalog):
    return read_plan(Path(os.environ["JIT_TEST_PLAN"]))

def fallback(inputs, reason):
    return {"served": "agent", "reason": reason}
"""


def test_cli_jit_run_executes_then_serves_from_cache(tmp_path: Path, monkeypatch) -> None:
    """`etch jit run` resolves a BYO generator + catalog, runs the validated plan, and caches it."""
    from etchplan_cli.main import app
    from etchplan_compiler.serializer import write_plan_json
    from typer.testing import CliRunner

    plan, catalog = _toy_plan_and_catalog(tmp_path)
    plan_path = tmp_path / "plan.json"
    write_plan_json(plan, plan_path)
    catalog_path = tmp_path / "catalog.json"
    catalog_path.write_text(json.dumps({"tools": [{"name": entry.name, "mutability": entry.mutability} for entry in catalog.entries]}), encoding="utf-8")
    (tmp_path / "jit_gen.py").write_text(_GENERATOR_MODULE, encoding="utf-8")
    inputs_path = tmp_path / "inputs.json"
    inputs_path.write_text(json.dumps({key: ("cust_eligible" if "customer" in key else "Please refund ord_eligible") for key in plan.inputs["schema"]["required"]}), encoding="utf-8")

    monkeypatch.chdir(tmp_path)  # so `module:attr` resolution finds jit_gen in cwd
    args = [
        "jit", "run", "do the refund",
        "--catalog", str(catalog_path),
        "--generator", "jit_gen:generator",
        "--fallback", "jit_gen:fallback",
        "--input", str(inputs_path),
        "--cache-dir", str(tmp_path / "cache"),
    ]
    runner = CliRunner()
    env = {"JIT_TEST_PLAN": str(plan_path)}
    first = runner.invoke(app, args, env=env)
    assert first.exit_code == 0, first.output
    out1 = json.loads(first.output)
    assert out1["status"] == "success" and out1["jit"]["cached"] is False

    second = runner.invoke(app, args, env=env)
    assert second.exit_code == 0, second.output
    out2 = json.loads(second.output)
    assert out2["jit"]["cached"] is True  # the second run skipped the generator
