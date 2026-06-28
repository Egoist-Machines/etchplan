"""Tests for the Etchplan MCP tool functions (the impl behind the MCP server; no mcp dep)."""

from __future__ import annotations

from pathlib import Path

from etchplan_ingest.jsonl_importer import read_jsonl
from etchplan_mcp import tools
from etchplan_store.repository import Repository


def _db_with_toy_traces(tmp_path: Path) -> str:
    """Build a temp database seeded with the toy refund traces."""
    db = tmp_path / "t.sqlite"
    repo = Repository(db)
    try:
        for trace in read_jsonl(Path("examples/toy_refund_agent/traces.jsonl")):
            repo.upsert_trace(trace)
    finally:
        repo.close()
    return str(db)


def test_status_counts_traces(tmp_path) -> None:
    """status() reports trace/pattern/plan counts for a database."""
    db = _db_with_toy_traces(tmp_path)
    st = tools.status(db)
    assert st["traces"] >= 5 and st["patterns"] == 0 and st["plans"] == 0


def test_mine_persists_and_compile_summarizes(tmp_path) -> None:
    """mine() finds + persists patterns; compile_workflow() returns a guarded-plan summary."""
    db = _db_with_toy_traces(tmp_path)
    mined = tools.mine(db, min_support=5)
    assert mined["count"] >= 1
    assert tools.status(db)["patterns"] >= 1  # persisted
    pattern_id = mined["patterns"][0]["pattern_id"]
    summary = tools.compile_workflow(db, pattern_id)
    assert summary["pattern_id"] == pattern_id and "compiled" in summary
    if summary["compiled"]:
        assert summary["plan_id"] and summary["nodes"] >= 1


def test_server_module_imports_without_mcp_installed() -> None:
    """Importing the server module must not require the optional mcp dependency."""
    from etchplan_mcp import server

    assert callable(server.build_server) and callable(server.main)
