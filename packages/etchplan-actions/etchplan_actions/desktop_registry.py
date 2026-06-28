# SPDX-License-Identifier: Apache-2.0
"""Runtime registry that puts macOS desktop replay on the plan trust loop.

A compiled desktop routine runs as an ordinary ExecutionPlan: one ``desktop.execute`` tool node behind
a ``mutation_gate`` policy. Riding the generic ``PlanExecutor`` means desktop replay inherits the same
trust machinery as every other plan, the approve-to-serve gate, canary rollout, drift kill-switch,
append-only audit, and mutation gate, rather than a parallel path.

Two safety screens sit in front of the live ``osascript`` call: the gate policy re-validates the
compiled AppleScript at runtime (``desktop_mutation_policy``), and the tool itself defaults to a
dry-run that compiles and validates but does not execute. ``desktop_registry`` (the default) never
controls the machine; ``desktop_registry_live`` enables real execution and is the explicit opt-in.

Honest note: GUI side effects are not truly idempotent, so the idempotency key here is an audit and
gate handle, not a replay-dedupe guarantee. The safety story for desktop replay leans on the osascript
screen, the approval gate, and the audit log, the same spine as plan execution.
"""

from __future__ import annotations

from typing import Any

from etchplan_runtime.registry import PolicyViolation, Registry

from etchplan_actions.desktop_ir import DesktopAction, compile_to_applescript, execute_applescript


def _to_actions(actions: list[dict[str, Any]] | None) -> list[DesktopAction]:
    """Coerce a node's serialized action list into DesktopAction objects."""
    return [DesktopAction(op=row["op"], app=row.get("app"), args=row.get("args", {})) for row in (actions or [])]


def build_desktop_registry(execute: bool = False, approve_mutations: bool = False) -> Registry:
    """Build a registry exposing ``desktop.execute`` and the ``desktop_mutation_policy`` gate.

    With ``execute=False`` (the default) the tool compiles and validates but never runs live, so a plan
    can be validated and shadowed safely. With ``execute=True`` it runs the compiled AppleScript via
    ``osascript`` (live control of this Mac); ``approve_mutations`` lets approval-gated verbs through
    the safety screen.
    """

    def desktop_execute(actions: list[dict[str, Any]] | None = None, idempotency_key: str | None = None, dry_run: bool = False) -> dict[str, Any]:
        """Compile a desktop routine to AppleScript, screen it, then validate (or run when enabled)."""
        del idempotency_key  # carried for the gate/audit; GUI effects are not idempotency-deduped
        script = compile_to_applescript(_to_actions(actions))
        return execute_applescript(script, approve_mutations=approve_mutations, dry_run=dry_run or not execute)

    def desktop_mutation_policy(payload: dict[str, Any]) -> None:
        """Runtime mutation gate: re-screen the compiled AppleScript and block on any safety violation."""
        from etchplan_validator.osascript_safety import validate_applescript

        script = compile_to_applescript(_to_actions(payload.get("actions")))
        violations = validate_applescript(script, approve_mutations=approve_mutations)
        if violations:
            raise PolicyViolation(f"desktop_mutation_blocked: {','.join(violations)}")

    return Registry(
        tools={"desktop.execute": desktop_execute},
        policies={"desktop_mutation_policy": desktop_mutation_policy},
    )


def desktop_registry() -> Registry:
    """Validate-only desktop registry (no live control); the safe default for ``etch run``."""
    return build_desktop_registry(execute=False)


def desktop_registry_live() -> Registry:
    """Live desktop registry: runs compiled AppleScript via osascript (controls this Mac)."""
    return build_desktop_registry(execute=True)
