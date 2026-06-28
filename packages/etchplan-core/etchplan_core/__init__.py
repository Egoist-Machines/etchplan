# SPDX-License-Identifier: Apache-2.0
"""Shared core package for Etchplan schemas and helpers."""

from etchplan_core import _compat
from etchplan_core.ids import stable_id

# Make legacy ``aec_*`` import paths resolve to the renamed ``etchplan_*`` packages.
# Every package imports etchplan_core, so this activates for the CLI and public API.
_compat.install()

__all__ = ["stable_id"]
