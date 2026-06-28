# SPDX-License-Identifier: Apache-2.0
"""Compile a captured/mined desktop routine into an ExecutionPlan that rides the plan trust loop.

The desktop substrate already compiles semantic actions to guarded AppleScript and runs them behind a
gate. This bridge wraps a routine as an ordinary ``ExecutionPlan`` (one ``desktop.execute`` tool node
behind a ``mutation_gate`` policy) via the shared ``routine_plan`` builder, so live desktop replay
inherits the SAME trust surface as plan execution. Run it with the desktop registry
(``etchplan_actions.desktop_registry``): validate-only by default, live execution behind the explicit
``desktop_registry_live`` opt-in and the approval gate.
"""

from __future__ import annotations

from typing import Any

from etchplan_actions.desktop_ir import DesktopAction, compile_to_applescript
from etchplan_core.schemas.plan import ExecutionPlan

from etchplan_compiler.routine_plan import compile_routine_to_plan


def _action_dict(action: DesktopAction) -> dict[str, Any]:
    """Serialize a DesktopAction to the plain dict a plan node carries."""
    return {"op": action.op, "app": action.app, "args": dict(action.args)}


def compile_desktop_routine_to_plan(actions: list[DesktopAction], name: str, workflow: str | None = None, description: str | None = None, parameterize: bool = False) -> ExecutionPlan:
    """Wrap a desktop routine as an ExecutionPlan with a mutation gate and a desktop.execute node.

    The compiled AppleScript is embedded in the plan description for inspection. With
    ``parameterize=True`` the routine's variable fields (typed text, field values) become declared plan
    inputs bound at run time (``etch run --input``), so one routine replays with fresh arguments.
    """
    serialized = [_action_dict(action) for action in actions]
    script = compile_to_applescript(actions)
    return compile_routine_to_plan(
        serialized,
        substrate="desktop",
        name=name,
        tool="desktop.execute",
        policy="desktop_mutation_policy",
        description=description or f"Desktop replay routine '{name}' ({len(actions)} actions).\n\n{script}",
        workflow=workflow,
        parameterize=parameterize,
        variable_keys=("keys", "value"),
    )
