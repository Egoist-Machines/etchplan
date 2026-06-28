# SPDX-License-Identifier: Apache-2.0
"""Local state directory for Etchplan, with back-compat for the legacy ``~/.aec`` dir.

New installs write local state (captured hook events, the generated capture script)
under ``~/.etchplan``; reads fall back to the legacy ``~/.aec`` location so captures
made before the rename keep working.
"""

from __future__ import annotations

import pathlib

STATE_DIR = pathlib.Path.home() / ".etchplan"
LEGACY_STATE_DIR = pathlib.Path.home() / ".aec"


def state_dir(create: bool = False) -> pathlib.Path:
    """Return the Etchplan state dir (``~/.etchplan``), creating it when ``create``."""
    if create:
        STATE_DIR.mkdir(exist_ok=True)
    return STATE_DIR


def meta_tools_dir(create: bool = False) -> pathlib.Path:
    """Directory of compiled meta-tool plans (``~/.etchplan/meta_tools``) the MCP server exposes."""
    path = STATE_DIR / "meta_tools"
    if create:
        path.mkdir(parents=True, exist_ok=True)
    return path


def jit_cache_dir(create: bool = False) -> pathlib.Path:
    """Directory of validated per-task JIT plans (``~/.etchplan/jit_cache``), keyed by task+catalog."""
    path = STATE_DIR / "jit_cache"
    if create:
        path.mkdir(parents=True, exist_ok=True)
    return path


def hook_events_path() -> pathlib.Path:
    """Default capture file: ``~/.etchplan/hook_events.jsonl``, or the legacy
    ``~/.aec/hook_events.jsonl`` when only that one exists (back-compat)."""
    new = STATE_DIR / "hook_events.jsonl"
    legacy = LEGACY_STATE_DIR / "hook_events.jsonl"
    if not new.exists() and legacy.exists():
        return legacy
    return new
