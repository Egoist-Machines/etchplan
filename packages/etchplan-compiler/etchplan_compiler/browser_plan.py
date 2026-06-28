# SPDX-License-Identifier: Apache-2.0
"""Compile a captured/mined browser routine into an ExecutionPlan that rides the plan trust loop.

The web analog of ``desktop_plan``: it wraps a browser routine as an ordinary ``ExecutionPlan`` (one
``browser.execute`` tool node behind a ``mutation_gate`` policy) via the shared ``routine_plan`` builder,
so live browser replay inherits the SAME trust surface as plan execution. Run it with the browser
registry (``etchplan_actions.browser_registry``): validate-only by default, live replay behind the
explicit ``browser_registry_live`` opt-in (a Playwright driver) and the approval gate.
"""

from __future__ import annotations

from typing import Any

from etchplan_actions.browser_ir import BrowserAction, browser_action_canonical
from etchplan_core.schemas.plan import ExecutionPlan

from etchplan_compiler.routine_plan import compile_routine_to_plan


def _action_dict(action: BrowserAction) -> dict[str, Any]:
    """Serialize a BrowserAction to the plain dict a plan node carries."""
    return {"op": action.op, "args": dict(action.args)}


def compile_browser_routine_to_plan(actions: list[BrowserAction], name: str, workflow: str | None = None, description: str | None = None, parameterize: bool = False) -> ExecutionPlan:
    """Wrap a browser routine as an ExecutionPlan with a mutation gate and a browser.execute node.

    With ``parameterize=True`` the routine's typed text and field values become declared plan inputs
    bound at run time, so one routine replays with fresh arguments (the navigation target stays baked,
    the way a desktop menu path does). The navigation summary is embedded in the plan description.
    """
    serialized = [_action_dict(action) for action in actions]
    summary = " -> ".join(browser_action_canonical(action) for action in actions)
    return compile_routine_to_plan(
        serialized,
        substrate="browser",
        name=name,
        tool="browser.execute",
        policy="browser_mutation_policy",
        description=description or f"Browser replay routine '{name}' ({len(actions)} actions).\n\n{summary}",
        workflow=workflow,
        parameterize=parameterize,
        variable_keys=("text", "value"),
    )
