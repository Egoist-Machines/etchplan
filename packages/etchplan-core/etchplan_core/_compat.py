# SPDX-License-Identifier: Apache-2.0
"""Backward-compatibility shim: resolve legacy ``aec_*`` imports to ``etchplan_*``.

The Python packages were renamed ``aec_*`` -> ``etchplan_*`` when the project took
the name Etchplan. This installs a meta-path finder so code written against the old
import paths (e.g. ``import aec_runtime.registry``, or a ``--registry
aec_runtime.registry:Registry`` spec) keeps working: each ``aec_<name>`` module is
served from the corresponding ``etchplan_<name>`` module, sharing the same classes
and functions so ``isinstance`` and identity checks across the two names agree.

Importing any ``etchplan_*`` package installs the finder (``etchplan_core`` is
imported by every package, and by the ``etch`` CLI), so the realistic entry points
activate it automatically.

This is a temporary compatibility layer; the ``aec_*`` aliases will be removed in a
future release. New code should import ``etchplan_*`` directly.
"""

from __future__ import annotations

import importlib
import importlib.abc
import importlib.util
import sys
from types import ModuleType

_OLD_PREFIX = "aec_"
_NEW_PREFIX = "etchplan_"


def _new_name(name: str) -> str | None:
    """Map a legacy ``aec_*`` dotted module name to its ``etchplan_*`` equivalent."""
    head, _, tail = name.partition(".")
    if not head.startswith(_OLD_PREFIX):
        return None
    new_head = _NEW_PREFIX + head[len(_OLD_PREFIX) :]
    return new_head if not tail else f"{new_head}.{tail}"


class _AecAliasFinder(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    """Serve legacy ``aec_*`` imports from the renamed ``etchplan_*`` packages.

    Must sit at the FRONT of ``sys.meta_path``: once a legacy parent package is
    aliased, the default ``PathFinder`` would otherwise resolve its submodules from
    the real directory and execute them a second time under the ``aec_*`` name.
    """

    def find_spec(self, fullname: str, path=None, target=None):  # noqa: ANN001
        new_name = _new_name(fullname)
        if new_name is None:
            return None
        try:
            if importlib.util.find_spec(new_name) is None:
                return None
        except (ImportError, AttributeError, ValueError):
            return None
        return importlib.util.spec_from_loader(fullname, self)

    def create_module(self, spec) -> ModuleType:  # noqa: ANN001
        new_name = _new_name(spec.name)
        assert new_name is not None  # find_spec only returns a spec for mappable names
        real = importlib.import_module(new_name)
        # A distinct module object whose namespace mirrors the real one: classes and
        # functions are shared by reference (so identity holds), but the real module's
        # own __name__/__spec__ are left untouched.
        alias = ModuleType(spec.name)
        alias.__dict__.update(real.__dict__)
        return alias

    def exec_module(self, module: ModuleType) -> None:
        # The real ``etchplan_*`` module is already executed under its own name.
        pass


def install() -> None:
    """Install the legacy-alias meta-path finder at the front of sys.meta_path (idempotent)."""
    if not any(isinstance(finder, _AecAliasFinder) for finder in sys.meta_path):
        sys.meta_path.insert(0, _AecAliasFinder())
