# SPDX-License-Identifier: Apache-2.0
"""Runtime registry that puts browser replay on the plan trust loop, the web analog of ``desktop_registry``.

A compiled browser routine runs as an ordinary ExecutionPlan: one ``browser.execute`` tool node behind a
``mutation_gate`` policy. Riding the generic ``PlanExecutor`` means browser replay inherits the same trust
machinery as every other plan, the approve-to-serve gate, canary rollout, drift kill-switch, audit, and
the mutation gate, instead of a parallel path.

Two safety screens sit in front of live control: the gate policy re-validates the routine at run time
(``browser_mutation_policy``), and the tool replays only when a driver is bound; ``browser_registry`` (the
default) is validate-only and never touches a browser. Live replay re-issues each SEMANTIC action through
a driver (locating elements by name/role, not coordinates), so it avoids the focus races that
coordinate clicks hit. ``PlaywrightBrowserDriver`` is the reference driver.

Honest note: web side effects are not idempotency-deduped, so the idempotency key here is an audit/gate
handle. The safety story leans on the browser safety screen, the approval gate, and the audit log.
"""

from __future__ import annotations

from typing import Any

from etchplan_runtime.registry import PolicyViolation, Registry


def build_browser_registry(driver: Any | None = None, approve_mutations: bool = False) -> Registry:
    """Build a registry exposing ``browser.execute`` and the ``browser_mutation_policy`` gate.

    With ``driver=None`` (the default) the tool validates the routine through the safety screen but never
    drives a browser, so a plan can be validated and shadowed safely. Bind a ``BrowserDriver`` to replay
    the routine live; ``approve_mutations`` lets destructive/financial controls past the safety screen.
    """

    def browser_execute(actions: list[dict[str, Any]] | None = None, idempotency_key: str | None = None, dry_run: bool = False) -> dict[str, Any]:
        """Screen a browser routine, then validate it (or re-issue each action through the driver)."""
        from etchplan_validator.browser_safety import validate_browser_routine

        del idempotency_key  # carried for the gate/audit; web effects are not idempotency-deduped
        rows = actions or []
        violations = validate_browser_routine(rows, approve_mutations=approve_mutations)
        if violations:
            return {"status": "rejected", "violations": violations, "executed": False}
        if dry_run or driver is None:
            return {"status": "validated", "violations": [], "executed": False, "actions": len(rows)}
        steps = [{"op": row["op"], "result": _summarize(driver.dispatch(row["op"], row.get("args", {})))} for row in rows]
        return {"status": "executed", "executed": True, "steps": steps}

    def browser_mutation_policy(payload: dict[str, Any]) -> None:
        """Runtime mutation gate: re-screen the routine and block on any safety violation."""
        from etchplan_validator.browser_safety import validate_browser_routine

        violations = validate_browser_routine(payload.get("actions") or [], approve_mutations=approve_mutations)
        if violations:
            raise PolicyViolation(f"browser_mutation_blocked: {','.join(violations)}")

    return Registry(
        tools={"browser.execute": browser_execute},
        policies={"browser_mutation_policy": browser_mutation_policy},
    )


def browser_registry() -> Registry:
    """Validate-only browser registry (no live control); the safe default for ``etch run``."""
    return build_browser_registry(driver=None)


def browser_registry_live() -> Registry:
    """Live browser registry: replays the routine through a Playwright driver (controls a real browser)."""
    return build_browser_registry(driver=PlaywrightBrowserDriver())


def _summarize(result: Any) -> Any:
    """Reduce a driver step result to an audit-safe value."""
    if result is None or isinstance(result, (str, int, float, bool)):
        return result
    return str(result)[:200]


class BrowserDriver:
    """Re-issues semantic browser actions. Subclasses implement one method per op; ``dispatch`` routes."""

    def dispatch(self, op: str, args: dict[str, Any]) -> Any:
        """Route one action to its op handler, locating elements by name/role rather than coordinates."""
        handler = getattr(self, op, None)
        if handler is None:
            raise ValueError(f"browser driver does not support op {op!r}")
        return handler(args)

    def navigate(self, args: dict[str, Any]) -> Any:
        raise NotImplementedError

    def click(self, args: dict[str, Any]) -> Any:
        raise NotImplementedError

    def type(self, args: dict[str, Any]) -> Any:  # noqa: A003 - mirrors the IR op name
        raise NotImplementedError

    def key(self, args: dict[str, Any]) -> Any:
        raise NotImplementedError

    def fill(self, args: dict[str, Any]) -> Any:
        raise NotImplementedError

    def select(self, args: dict[str, Any]) -> Any:
        raise NotImplementedError


_KEY_ALIASES = {"Return": "Enter", "Enter": "Enter", "Tab": "Tab", "Space": "Space", "Escape": "Escape"}


class PlaywrightBrowserDriver(BrowserDriver):  # pragma: no cover - requires Playwright + a live browser
    """Reference live driver: re-issues actions through Playwright using accessible name/role locators.

    Locating by role/name/label/placeholder (not pixels) is the robust replay path, and it readies each
    element before acting, which is what avoids the post-navigate focus races coordinate clicks hit.
    Needs the optional ``browser`` extra (``playwright``) and a browser (``playwright install chromium``).
    """

    def __init__(self, headless: bool = False, timeout_ms: int = 10000) -> None:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise RuntimeError(
                "Live browser replay needs Playwright. Install the optional extra: `uv pip install "
                "'etchplan[browser]'` then `playwright install chromium`. The capture, mining, and "
                "validate-only replay paths work without it."
            ) from exc
        self._pw = sync_playwright().start()
        self._browser = self._pw.chromium.launch(headless=headless)
        self.page = self._browser.new_page()
        self.page.set_default_timeout(timeout_ms)

    def navigate(self, args: dict[str, Any]) -> Any:
        return self.page.goto(str(args.get("url", "")))

    def click(self, args: dict[str, Any]) -> Any:
        name, role = args.get("name", ""), args.get("role")
        locator = self.page.get_by_role(role, name=name) if role else self.page.get_by_text(name, exact=False)
        return locator.first.click()

    def type(self, args: dict[str, Any]) -> Any:  # noqa: A003
        return self.page.keyboard.type(str(args.get("text", "")))

    def key(self, args: dict[str, Any]) -> Any:
        return self.page.keyboard.press(_KEY_ALIASES.get(str(args.get("key", "")), str(args.get("key", ""))))

    def fill(self, args: dict[str, Any]) -> Any:
        return self.page.get_by_label(str(args.get("field", ""))).fill(str(args.get("value", "")))

    def select(self, args: dict[str, Any]) -> Any:
        return self.page.get_by_label(str(args.get("field", ""))).select_option(str(args.get("value", "")))
