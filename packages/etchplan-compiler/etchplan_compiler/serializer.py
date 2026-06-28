# SPDX-License-Identifier: Apache-2.0
"""ExecutionPlan YAML and JSON serialization helpers."""

from __future__ import annotations

import json
from pathlib import Path

import yaml
from etchplan_core.schemas.plan import ExecutionPlan


def write_plan_yaml(plan: ExecutionPlan, path: Path) -> None:
    """Write an ExecutionPlan as readable YAML."""
    path.write_text(yaml.safe_dump(plan.model_dump(mode="json"), sort_keys=False), encoding="utf-8")


def read_plan(path: Path) -> ExecutionPlan:
    """Read an ExecutionPlan from YAML or JSON by file extension."""
    content = path.read_text(encoding="utf-8")
    payload = json.loads(content) if path.suffix == ".json" else yaml.safe_load(content)
    return ExecutionPlan.model_validate(payload)


def write_plan_json(plan: ExecutionPlan, path: Path) -> None:
    """Write an ExecutionPlan as formatted JSON."""
    path.write_text(json.dumps(plan.model_dump(mode="json"), indent=2, sort_keys=True), encoding="utf-8")
