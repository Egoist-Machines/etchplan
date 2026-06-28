# SPDX-License-Identifier: Apache-2.0
"""Tests for `etch mcp install`: the pure config builders, the safe merge/append, and the CLI."""

from __future__ import annotations

import json
import tomllib

import pytest
import typer
from etchplan_cli.main import (
    MCP_CLIENTS,
    _append_mcp_toml,
    _mcp_config_target,
    _merge_mcp_json,
    _resolve_etchplan_mcp,
    app,
)
from etchplan_ingest.setup_assets import mcp_json_config, mcp_server_command, mcp_toml_block
from typer.testing import CliRunner

runner = CliRunner()


def test_server_command_simple_and_multiword():
    assert mcp_server_command("etchplan-mcp") == {"command": "etchplan-mcp", "args": []}
    assert mcp_server_command("uvx --from etchplan[mcp] etchplan-mcp") == {
        "command": "uvx",
        "args": ["--from", "etchplan[mcp]", "etchplan-mcp"],
    }


def test_server_command_registry_sets_env():
    spec = mcp_server_command("etchplan-mcp", registry="my_tools:registry")
    assert spec["env"] == {"ETCHPLAN_REGISTRY": "my_tools:registry"}


def test_json_config_shape():
    cfg = mcp_json_config("etchplan-mcp", name="etchplan")
    assert cfg == {"mcpServers": {"etchplan": {"command": "etchplan-mcp", "args": []}}}


def test_toml_block_is_valid_toml():
    block = mcp_toml_block("uvx --from etchplan[mcp] etchplan-mcp", name="etchplan", registry="m:r")
    parsed = tomllib.loads(block)
    server = parsed["mcp_servers"]["etchplan"]
    assert server["command"] == "uvx"
    assert server["args"] == ["--from", "etchplan[mcp]", "etchplan-mcp"]
    assert server["env"] == {"ETCHPLAN_REGISTRY": "m:r"}


def test_resolve_command_honors_override():
    assert _resolve_etchplan_mcp("my-custom-cmd --flag") == "my-custom-cmd --flag"


@pytest.mark.parametrize("client", MCP_CLIENTS)
def test_config_target_known_clients(client):
    fmt, path = _mcp_config_target(client)
    assert fmt in {"json", "toml"}
    assert path.name in {".mcp.json", "mcp.json", "claude_desktop_config.json", "config.toml"}


def test_config_target_unknown_client_raises():
    with pytest.raises(typer.BadParameter):
        _mcp_config_target("emacs")


def test_merge_json_preserves_existing_and_backs_up(tmp_path):
    cfg = tmp_path / "mcp.json"
    cfg.write_text(json.dumps({"mcpServers": {"other": {"command": "x"}}, "unrelated": 1}), encoding="utf-8")
    backup = _merge_mcp_json(cfg, "etchplan", {"command": "etchplan-mcp", "args": []})
    data = json.loads(cfg.read_text(encoding="utf-8"))
    assert data["mcpServers"]["etchplan"] == {"command": "etchplan-mcp", "args": []}
    assert data["mcpServers"]["other"] == {"command": "x"}  # untouched
    assert data["unrelated"] == 1  # untouched
    assert backup is not None and backup.exists()


def test_merge_json_creates_when_missing(tmp_path):
    cfg = tmp_path / "nested" / "mcp.json"
    backup = _merge_mcp_json(cfg, "etchplan", {"command": "etchplan-mcp", "args": []})
    assert backup is None  # nothing to back up
    assert json.loads(cfg.read_text(encoding="utf-8"))["mcpServers"]["etchplan"]["command"] == "etchplan-mcp"


def test_append_toml_appends_then_is_idempotent(tmp_path):
    cfg = tmp_path / "config.toml"
    cfg.write_text('model = "gpt-5.5"\n', encoding="utf-8")
    backup, present = _append_mcp_toml(cfg, "etchplan", mcp_toml_block("etchplan-mcp"))
    assert present is False and backup is not None
    parsed = tomllib.loads(cfg.read_text(encoding="utf-8"))
    assert parsed["model"] == "gpt-5.5"  # existing setting preserved
    assert parsed["mcp_servers"]["etchplan"]["command"] == "etchplan-mcp"
    # second call detects the block and leaves the file unchanged
    before = cfg.read_text(encoding="utf-8")
    backup2, present2 = _append_mcp_toml(cfg, "etchplan", mcp_toml_block("etchplan-mcp"))
    assert present2 is True and backup2 is None
    assert cfg.read_text(encoding="utf-8") == before


def test_cli_install_writes_project_mcp_json(tmp_path, monkeypatch):
    # claude-code targets ./.mcp.json, so run from a temp cwd to avoid touching the real one.
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["mcp", "install", "--client", "claude-code", "--write", "--command", "etchplan-mcp"])
    assert result.exit_code == 0, result.output
    data = json.loads((tmp_path / ".mcp.json").read_text(encoding="utf-8"))
    assert data["mcpServers"]["etchplan"]["command"] == "etchplan-mcp"


def test_cli_install_dry_run_writes_nothing(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["mcp", "install", "--client", "claude-code"])
    assert result.exit_code == 0
    assert "dry run" in result.output.lower()
    assert not (tmp_path / ".mcp.json").exists()
