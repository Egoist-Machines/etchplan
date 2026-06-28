"""Persistent shadow-agreement tally + the approve-to-trust gate (`etch plans approve`)."""

from __future__ import annotations

import json

import pytest
import typer
from etchplan_cli.main import _load_obj, plans_approve
from etchplan_compiler.serializer import write_plan_json
from etchplan_runtime.executor import PlanExecutor
from etchplan_store.repository import Repository


def _byo():
    """Resolve the example plan/registry/agent through the real CLI loader."""
    return (
        _load_obj("examples.byo.my_tools:build_plan")(),
        _load_obj("examples.byo.my_tools:build_registry")(),
        _load_obj("examples.byo.my_tools:my_agent"),
    )


def test_record_shadow_round_trip(tmp_path) -> None:
    """Shadow verdicts tally per plan and surface in shadow_plan_ids."""
    repo = Repository(tmp_path / "s.sqlite")
    try:
        for _ in range(3):
            repo.record_shadow("plan_x", "match")
        repo.record_shadow("plan_x", "mismatch")
        assert repo.shadow_stats("plan_x") == {"match": 3, "mismatch": 1}
        assert repo.shadow_stats("never") == {}
        assert repo.shadow_plan_ids() == ["plan_x"]
    finally:
        repo.close()


def test_shadow_run_records_verdict_and_keeps_serving_stats_clean(tmp_path) -> None:
    """A shadow run tallies its verdict but does NOT count toward plan_stats (it is not serving)."""
    plan, registry, agent = _byo()
    repo = Repository(tmp_path / "shadow.sqlite")
    try:
        result = PlanExecutor(plan, registry=registry, fallback_agent=agent, shadow=True, repository=repo).run({"city": "London"})
        assert result["shadow"]["verdict"] == "match"
        assert repo.shadow_stats(plan.metadata.plan_id) == {"match": 1}
        # serving stats untouched, shadow runs don't pollute ROI/drift
        assert repo.plan_run_stats(plan.metadata.plan_id) is None
    finally:
        repo.close()


def test_plans_approve_flips_status_and_writes(tmp_path) -> None:
    """`etch plans approve` sets approval_status in the plan artifact (default: no evidence bar)."""
    plan, _, _ = _byo()
    plan_path = tmp_path / "plan.json"
    write_plan_json(plan, plan_path)
    plans_approve(plan_path, db=tmp_path / "s.sqlite", status="approved", min_matches=0, max_mismatch_rate=1.0, out=None)
    assert json.loads(plan_path.read_text())["metadata"]["approval_status"] == "approved"
    # revoke back to draft
    plans_approve(plan_path, db=tmp_path / "s.sqlite", status="draft", min_matches=0, max_mismatch_rate=1.0, out=None)
    assert json.loads(plan_path.read_text())["metadata"]["approval_status"] == "draft"


def test_plans_approve_refuses_without_enough_evidence(tmp_path) -> None:
    """The evidence bar refuses approval until enough shadow matches accrue, then allows it."""
    plan, _, _ = _byo()
    plan_path = tmp_path / "plan.json"
    write_plan_json(plan, plan_path)
    db = tmp_path / "s.sqlite"
    repo = Repository(db)
    try:
        repo.record_shadow(plan.metadata.plan_id, "match")  # only 1 match
    finally:
        repo.close()
    with pytest.raises(typer.Exit):
        plans_approve(plan_path, db=db, status="approved", min_matches=5, max_mismatch_rate=1.0, out=None)
    assert json.loads(plan_path.read_text())["metadata"]["approval_status"] != "approved"  # unchanged
    # accrue more matches -> approval now passes the bar
    repo = Repository(db)
    try:
        for _ in range(4):
            repo.record_shadow(plan.metadata.plan_id, "match")
    finally:
        repo.close()
    plans_approve(plan_path, db=db, status="approved", min_matches=5, max_mismatch_rate=1.0, out=None)
    assert json.loads(plan_path.read_text())["metadata"]["approval_status"] == "approved"


def test_plans_approve_refuses_on_high_mismatch_rate(tmp_path) -> None:
    """A routine that disagrees with the agent too often cannot be approved under a strict rate bar."""
    plan, _, _ = _byo()
    plan_path = tmp_path / "plan.json"
    write_plan_json(plan, plan_path)
    db = tmp_path / "s.sqlite"
    repo = Repository(db)
    try:
        repo.record_shadow(plan.metadata.plan_id, "match")
        repo.record_shadow(plan.metadata.plan_id, "mismatch")  # 50% mismatch
    finally:
        repo.close()
    with pytest.raises(typer.Exit):
        plans_approve(plan_path, db=db, status="approved", min_matches=1, max_mismatch_rate=0.0, out=None)
