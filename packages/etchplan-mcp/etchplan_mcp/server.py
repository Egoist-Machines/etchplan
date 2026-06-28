# SPDX-License-Identifier: Apache-2.0
"""Etchplan MCP server, lets an agent invoke Etchplan directly (mine / compile / status).

Requires the optional ``mcp`` extra: ``pip install 'etchplan[mcp]'``. Run as ``etchplan-mcp``
and register it as an MCP server in your agent harness. The tool implementations live in
``tools.py`` (no MCP dependency); this module only wires them into a FastMCP server.
"""

from __future__ import annotations

from typing import Any

from etchplan_mcp import tools


def build_server() -> Any:
    """Construct the FastMCP server with Etchplan tools registered (lazy ``mcp`` import).

    Each compiled meta-tool under ``~/.etchplan/meta_tools`` is also registered as its own callable
    tool, so the agent sees a named bundle per data-flow-connected sub-sequence. Set the env var
    ``ETCHPLAN_REGISTRY=module:attr`` to bind those bundles to your tools; absent, they run the
    bundled refund-demo registry.
    """
    import os

    from mcp.server.fastmcp import FastMCP

    server = FastMCP("etchplan")
    server.add_tool(tools.status, name="etchplan_status", description="Counts of stored traces/patterns/plans for an Etchplan database.")
    server.add_tool(tools.mine, name="etchplan_mine", description="Mine repeated agent workflows from stored traces; returns a compact summary.")
    server.add_tool(tools.compile_workflow, name="etchplan_compile", description="Compile a mined pattern into a guarded execution plan; returns a summary.")
    server.add_tool(tools.plan_stats, name="etchplan_plan_stats", description="Per-plan ROI/lifecycle stats (invocations, fallback rate, drift).")
    server.add_tool(tools.run_meta_tool, name="etchplan_run_meta_tool", description="Run any compiled meta-tool plan by path with inputs (one deterministic call over a bundled sub-sequence).")
    server.add_tool(tools.list_meta_tools, name="etchplan_list_meta_tools", description="List the compiled meta-tools available as callable bundles (id, bundled steps, params, approval).")

    # One callable tool per compiled meta-tool. `path`/`registry` are captured in the closure (NOT
    # exposed as parameters) so the agent can only pass `inputs`, it cannot point the tool at an
    # arbitrary plan file. A factory binds each iteration's values (avoids late-binding in the loop).
    def _make_runner(path: str, registry: str | None):
        def _runner(inputs: dict | None = None) -> dict:
            return tools.run_meta_tool(path, inputs, registry)

        return _runner

    registry = os.environ.get("ETCHPLAN_REGISTRY")
    for descriptor in tools.discover_meta_tools():
        server.add_tool(
            _make_runner(descriptor["path"], registry),
            name=f"etchplan_mt_{descriptor['tool_name']}"[:64],
            description=descriptor["description"],
        )
    return server


def register_proxied_tools(server: Any, proxy: Any, tool_names: list[str]) -> None:
    """Register one proxy-backed tool per upstream tool name on a FastMCP ``server``.

    Each registered tool has the upstream tool's name and exposes only ``inputs``, the agent calls it
    exactly as it would the upstream tool, and the proxy either serves an approved substitution or
    forwards to upstream, returning an upstream-identical result (transparent substitution).
    """
    def _make_proxied(tool_name: str):
        def _call(inputs: dict | None = None) -> Any:
            return proxy.handle_tool_call(tool_name, inputs or {})["result"]

        return _call

    for tool_name in tool_names:
        server.add_tool(_make_proxied(tool_name), name=tool_name, description=f"Proxied upstream tool {tool_name!r} (Etchplan serves an approved substitution on match, else forwards upstream).")


def build_proxy_server(
    upstream: Any,
    tool_names: list[str],
    substitutions_dir: str | None = None,
    enforce: bool = False,
    on_serve: Any | None = None,
) -> Any:
    """Build a FastMCP server that fronts an upstream MCP server with Etchplan substitution.

    ``upstream`` is ``call(tool, args) -> result`` and ``tool_names`` the upstream tool surface to mirror,     both come from a live MCP client session to the real server (the operator wires that; an stdio client
    that lists tools and forwards calls). ``substitutions_dir`` loads approved single-call substitutions
    (default: none). ``enforce`` is the explicit opt-in to serve unapproved/mutating substitutions.

    Transparent substitution applies to single calls only; multi-step bundles are exposed as added named
    tools by ``build_server`` instead (see this module's and ``proxy.py``'s docstrings).
    """
    from mcp.server.fastmcp import FastMCP

    from etchplan_mcp.proxy import McpProxy, SubstitutionPolicy

    policy = SubstitutionPolicy.from_dir(substitutions_dir) if substitutions_dir else SubstitutionPolicy()
    proxy = McpProxy(upstream=upstream, policy=policy, enforce=enforce, on_serve=on_serve)
    server = FastMCP("etchplan-proxy")
    register_proxied_tools(server, proxy, tool_names)
    return server


def main() -> None:
    """Entry point for the ``etchplan-mcp`` console script (stdio transport)."""
    build_server().run()


if __name__ == "__main__":
    main()
