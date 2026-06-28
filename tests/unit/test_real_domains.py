# SPDX-License-Identifier: Apache-2.0
"""Real, structured trace corpora over live public APIs, they compile to zero-model-call routines.

These corpora (committed under examples/real_traces/) are gathered by cheap agents calling no-auth public
APIs. Each is a recurring multi-step workflow with a caller-supplied entry parameter and cross-step data
flow, Etchplan's sweet spot, and now fully compiles (no broad ``unbindable_arguments`` refusal), because
the binder treats a single-token caller value as an ``ambient`` parameter and the slotter recognizes real
identifiers (IPs, UUIDs). Free-text churn (multi-token shell/edit args) still refuses, see the discriminator.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from etchplan_cli.main import _compute_yield
from etchplan_compiler.planner import compile_pattern
from etchplan_ingest.jsonl_importer import read_jsonl
from etchplan_miner.flows import _is_parameter_shaped
from etchplan_miner.sequence_mining import mine_patterns

DOMAINS = ["weather_brief", "ip_weather", "zip_weather", "github_repo", "word_assoc", "pokemon"]


def _patterns(domain: str):
    corpus = Path("examples/real_traces") / domain / "traces.jsonl"
    traces = read_jsonl(corpus, source="real_api_agent")
    assert len(traces) >= 15, f"expected the committed {domain} corpus"
    return mine_patterns(traces, min_support=3)


@pytest.mark.parametrize("domain", DOMAINS)
def test_real_domain_compiles_to_zero_model_routine(domain: str) -> None:
    """Each real structured corpus mines one recurring workflow that compiles with no model calls."""
    patterns = _patterns(domain)
    report = _compute_yield(patterns, min_compile_support=3)
    assert report["compiled"] >= 1, f"{domain} should compile (got refused={report['refused']})"
    assert report["refusal_histogram"].get("unbindable_arguments", 0) == 0  # the broad error is gone

    compilable = next(p for p in patterns if p.support >= 3)
    plan = compile_pattern(compilable)
    assert all(node.type != "model.generate" for node in plan.nodes)  # deterministic, zero model calls


def test_weather_brief_binds_city_param_and_varying_coordinate_flows() -> None:
    """weather_brief: the city is a caller (ambient/message) param; lat/lon flow from geocode's output."""
    pattern = next(p for p in _patterns("weather_brief") if p.support >= 3)
    bindings = {step.name: step.arg_bindings for step in pattern.steps}
    forecast = bindings["weather.forecast"]
    assert forecast["latitude"].startswith("flow:") and forecast["longitude"].startswith("flow:")
    geocode_city = bindings["weather.geocode"]["name"]
    assert geocode_city.startswith(("ambient:", "input:"))  # caller supplies the city


def test_parameter_shape_discriminator() -> None:
    """Single-token values are caller parameters; multi-token / long / multi-line free text is not."""
    assert _is_parameter_shaped(["Tokyo", "Paris"])              # city names
    assert _is_parameter_shaped(["torvalds/linux", "psf/requests"])  # repo slugs
    assert _is_parameter_shaped(["90210", "10001"])              # zip codes
    assert _is_parameter_shaped([8.8, 1.1])                      # numbers (coordinates)
    assert not _is_parameter_shaped(["git commit -m 'fix bug'"])  # shell command (whitespace)
    assert not _is_parameter_shaped(["def f():\n    return 1"])   # code edit (multi-line)
    assert not _is_parameter_shaped(["x" * 200])                  # long blob
