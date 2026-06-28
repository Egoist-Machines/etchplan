# SPDX-License-Identifier: Apache-2.0
"""Backward-compatibility for the aec_* -> etchplan_* rename.

These guard the compatibility promises made when the project was renamed: legacy
import paths, the legacy plan ``apiVersion``, and the legacy report
``schema_version`` must all keep working so artifacts and integrations written
against the old names do not break.
"""

from __future__ import annotations

import importlib
import json
from pathlib import Path

import etchplan_core  # noqa: F401  -- importing core installs the legacy-alias finder


def test_legacy_import_paths_resolve_to_etchplan() -> None:
    """``import aec_runtime.registry`` resolves the same classes as etchplan_runtime."""
    import aec_core.ids  # legacy top-level package + submodule
    import aec_runtime.registry  # legacy submodule
    import etchplan_core.ids
    import etchplan_runtime.registry

    # Shared by reference across both names, so isinstance/identity checks agree.
    assert aec_core.ids.stable_id is etchplan_core.ids.stable_id
    assert aec_runtime.registry.Registry is etchplan_runtime.registry.Registry
    # A module:attr spec written against the old path still resolves the same object.
    from aec_runtime.registry import Registry as LegacyRegistry
    from etchplan_runtime.registry import Registry

    assert LegacyRegistry is Registry


def test_legacy_module_spec_string_imports() -> None:
    """A ``--registry aec_compiler.serializer:...`` style spec imports cleanly."""
    legacy = importlib.import_module("aec_compiler.serializer")
    current = importlib.import_module("etchplan_compiler.serializer")
    # Same source file, shared namespace, public callables are identical objects.
    assert legacy.read_plan is current.read_plan


def test_legacy_plan_apiversion_still_validates() -> None:
    """A plan saved with the pre-rename ``aec/v1alpha1`` apiVersion still loads."""
    from etchplan_core.schemas.plan import ExecutionPlan

    plan_dict = json.loads(Path("examples/byo/plan.json").read_text(encoding="utf-8"))
    assert plan_dict["apiVersion"] == "etchplan/v1alpha1"  # examples use the new value
    plan_dict["apiVersion"] = "aec/v1alpha1"  # simulate an artifact from an older build
    plan = ExecutionPlan.model_validate(plan_dict)
    assert plan.apiVersion == "aec/v1alpha1"


def test_legacy_report_schema_version_imports() -> None:
    """A benchmark report tagged with the legacy ``aec.*`` schema_version still imports."""
    from etchplan_ingest.benchmark_importers import _canonical_schema, load_modal_benchmark_report

    assert _canonical_schema("aec.benchmark_report.v1") == "etchplan.benchmark_report.v1"
    assert _canonical_schema("etchplan.benchmark_report.v1") == "etchplan.benchmark_report.v1"
    # The committed reports under examples/benchmark_reports/ are recorded with aec.* tags.
    report, _ = load_modal_benchmark_report(Path("examples/benchmark_reports/appworld_modal_report.json"))
    assert report["schema_version"].startswith("aec.")  # preserved as recorded
