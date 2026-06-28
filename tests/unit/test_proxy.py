# SPDX-License-Identifier: Apache-2.0
"""MCP proxy: transparent single-call substitution with approve-to-serve + a mutation gate, else forward."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from etchplan_mcp.proxy import (
    McpProxy,
    Substitution,
    SubstitutionPolicy,
    input_signature,
)


def _approved(tool: str, args: dict, response, **kwargs) -> Substitution:
    return Substitution(tool=tool, signature=input_signature(args), response=response, approval_status="approved", **kwargs)


def test_servable_gate_approve_to_serve_and_mutation() -> None:
    """A substitution serves only when approved; a mutating one never serves without enforce."""
    draft = Substitution(tool="t", signature="s", response=1, approval_status="draft")
    approved = Substitution(tool="t", signature="s", response=1, approval_status="approved")
    mutating = Substitution(tool="t", signature="s", response=1, approval_status="approved", mutating=True)
    assert draft.servable(enforce=False) is False
    assert approved.servable(enforce=False) is True
    assert mutating.servable(enforce=False) is False  # approved but mutating -> held back
    assert draft.servable(enforce=True) is True       # enforce overrides approve-to-serve
    assert mutating.servable(enforce=True) is True     # ...and the mutation gate


def test_policy_lookup_matches_exact_args() -> None:
    """lookup returns the substitution only for the exact (tool, args) it was registered against."""
    policy = SubstitutionPolicy()
    policy.add(_approved("search", {"q": "etchplan"}, {"hits": 3}))
    assert policy.lookup("search", {"q": "etchplan"}) is not None
    assert policy.lookup("search", {"q": "other"}) is None        # different args -> miss
    assert policy.lookup("other", {"q": "etchplan"}) is None      # different tool -> miss


def test_proxy_serves_on_match_without_calling_upstream() -> None:
    """A matching approved substitution is served deterministically; upstream is never called."""
    calls: list[tuple[str, dict]] = []

    def upstream(tool, args):
        calls.append((tool, args))
        return {"from": "upstream"}

    served: list[dict] = []
    policy = SubstitutionPolicy()
    policy.add(_approved("search", {"q": "etchplan"}, {"from": "etchplan"}, cost_usd=0.02, latency_ms=120.0))
    proxy = McpProxy(upstream=upstream, policy=policy, on_serve=served.append)

    out = proxy.handle_tool_call("search", {"q": "etchplan"})
    assert out["served_by"] == "etchplan"
    assert out["result"] == {"from": "etchplan"}
    assert out["saved_usd"] == 0.02 and out["saved_ms"] == 120.0
    assert calls == []          # upstream not called
    assert served and served[0]["tool"] == "search"  # on_serve hook fired (for a savings ledger)


def test_proxy_forwards_on_miss() -> None:
    """A call with no matching substitution is forwarded to upstream and returned verbatim."""
    calls: list[tuple[str, dict]] = []

    def upstream(tool, args):
        calls.append((tool, args))
        return {"from": "upstream"}

    proxy = McpProxy(upstream=upstream, policy=SubstitutionPolicy())
    out = proxy.handle_tool_call("search", {"q": "anything"})
    assert out["served_by"] == "upstream"
    assert out["result"] == {"from": "upstream"}
    assert calls == [("search", {"q": "anything"})]


def test_proxy_does_not_serve_draft_unless_enforced() -> None:
    """A draft (unapproved) substitution forwards upstream by default; enforce makes it serve."""
    def upstream(tool, args):
        return {"from": "upstream"}

    policy = SubstitutionPolicy()
    policy.add(Substitution(tool="t", signature=input_signature({}), response={"from": "etchplan"}, approval_status="draft"))
    assert McpProxy(upstream, policy).handle_tool_call("t", {})["served_by"] == "upstream"
    assert McpProxy(upstream, policy, enforce=True).handle_tool_call("t", {})["served_by"] == "etchplan"


def test_policy_from_dir_loads_and_skips_malformed(tmp_path: Path) -> None:
    """from_dir computes the signature from match_inputs and skips malformed files (not fatal)."""
    (tmp_path / "good.json").write_text(json.dumps({
        "tool": "search", "match_inputs": {"q": "etchplan"}, "response": {"hits": 3}, "approval_status": "approved",
    }), encoding="utf-8")
    (tmp_path / "bad.json").write_text("{ not json", encoding="utf-8")
    (tmp_path / "incomplete.json").write_text(json.dumps({"tool": "x"}), encoding="utf-8")  # no response

    policy = SubstitutionPolicy.from_dir(tmp_path)
    assert len(policy.substitutions) == 1
    assert policy.lookup("search", {"q": "etchplan"}) is not None


def test_build_proxy_server_registers_transparent_tools(tmp_path: Path) -> None:
    """build_proxy_server mirrors upstream tools by name, serving a substitution on match else forwarding."""
    pytest.importorskip("mcp.server.fastmcp")
    from etchplan_mcp.server import build_proxy_server

    (tmp_path / "sub.json").write_text(json.dumps({
        "tool": "search", "match_inputs": {"q": "etchplan"}, "response": {"from": "etchplan"}, "approval_status": "approved",
    }), encoding="utf-8")

    forwarded: list[tuple[str, dict]] = []

    def upstream(tool, args):
        forwarded.append((tool, args))
        return {"from": "upstream"}

    server = build_proxy_server(upstream, tool_names=["search"], substitutions_dir=str(tmp_path))
    tool = server._tool_manager._tools["search"]
    assert list(tool.parameters.get("properties", {})) == ["inputs"]  # transparent: only inputs exposed

    assert tool.fn(inputs={"q": "etchplan"}) == {"from": "etchplan"}   # match -> served, upstream untouched
    assert forwarded == []
    assert tool.fn(inputs={"q": "miss"}) == {"from": "upstream"}        # miss -> forwarded
    assert forwarded == [("search", {"q": "miss"})]


_UPSTREAM_MODULE = """
def upstream(tool, args):
    return {"from": "upstream", "tool": tool}

def factory():
    return upstream, ["search", "fetch"]
"""


def test_cli_serve_mcp_proxy_wires_upstream_and_policy(tmp_path: Path, monkeypatch) -> None:
    """`etch serve mcp-proxy` resolves the BYO upstream factory and passes the policy dir + enforce flag."""
    pytest.importorskip("mcp.server.fastmcp")
    import etchplan_mcp.server as mcp_server
    from etchplan_cli.main import app
    from typer.testing import CliRunner

    (tmp_path / "up.py").write_text(_UPSTREAM_MODULE, encoding="utf-8")
    captured: dict = {}

    class _FakeServer:
        def run(self) -> None:
            captured["ran"] = True

    def _fake_build(call, tool_names, substitutions_dir=None, enforce=False):
        captured.update(call=call, tool_names=tool_names, substitutions_dir=substitutions_dir, enforce=enforce)
        return _FakeServer()

    monkeypatch.setattr(mcp_server, "build_proxy_server", _fake_build)  # don't start a real blocking server
    monkeypatch.chdir(tmp_path)  # so `up:factory` resolves from cwd
    result = CliRunner().invoke(app, ["serve", "mcp-proxy", "--upstream", "up:factory", "--substitutions", str(tmp_path), "--enforce"])
    assert result.exit_code == 0, result.output
    assert captured["tool_names"] == ["search", "fetch"]
    assert captured["substitutions_dir"] == str(tmp_path)
    assert captured["enforce"] is True
    assert captured["call"]("search", {}) == {"from": "upstream", "tool": "search"}  # forwards to the resolved upstream
    assert captured.get("ran") is True
