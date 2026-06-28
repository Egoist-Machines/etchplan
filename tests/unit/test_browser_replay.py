# SPDX-License-Identifier: Apache-2.0
"""Tests for the browser replay substrate: IR, safety screen, trust-loop plan, and driver re-issue."""

from __future__ import annotations

from etchplan_actions.browser_ir import BrowserAction, action_to_event, actions_from_events, browser_action_canonical
from etchplan_actions.browser_registry import BrowserDriver, browser_registry, build_browser_registry
from etchplan_compiler.browser_plan import compile_browser_routine_to_plan
from etchplan_ingest.normalizer import normalize_trace
from etchplan_runtime.executor import PlanExecutor
from etchplan_runtime.templating import resolve_value
from etchplan_validator.browser_safety import validate_browser_routine


def _search_routine(term: str = "etchplan") -> list[BrowserAction]:
    return [
        BrowserAction("navigate", {"url": "https://duckduckgo.com"}),
        BrowserAction("click", {"name": "search box"}),
        BrowserAction("type", {"text": term}),
        BrowserAction("key", {"key": "Return"}),
    ]


def test_browser_action_canonical_excludes_variable_text() -> None:
    """Canonical labels bind to host/element name/key, never to the typed query."""
    assert browser_action_canonical(BrowserAction("navigate", {"url": "https://duckduckgo.com/?q=x"})) == "browser:navigate:duckduckgo.com"
    assert browser_action_canonical(BrowserAction("click", {"name": "Add to cart"})) == "browser:click:Add to cart"
    assert browser_action_canonical(BrowserAction("type", {"text": "anything"})) == "browser:type"


def test_browser_action_round_trips_through_events() -> None:
    """action_to_event and actions_from_events invert: a routine survives the normalized-trace round-trip."""
    routine = _search_routine("query")
    raw = {"trace_id": "t1", "started_at": None, "ended_at": None, "status": "success",
           "events": [action_to_event(a, i) for i, a in enumerate(routine)]}
    trace = normalize_trace(raw, source="test")
    restored = actions_from_events(trace.events)
    assert [a.op for a in restored] == ["navigate", "click", "type", "key"]
    assert restored[1].args["name"] == "search box"      # structural field survives via metadata
    assert restored[2].args["text"] == "query"           # variable field survives via slotted input


def test_browser_safety_blocks_unsafe_schemes_and_credentials() -> None:
    """Non-web navigations and credential entry are refused; benign routines pass."""
    assert "unsafe_scheme:javascript" in validate_browser_routine([BrowserAction("navigate", {"url": "javascript:alert(1)"})])
    assert "unsafe_scheme:file" in validate_browser_routine([BrowserAction("navigate", {"url": "file:///etc/passwd"})])
    assert "credential_entry" in validate_browser_routine([BrowserAction("fill", {"field": "Password", "value": "x"})])
    assert validate_browser_routine(_search_routine()) == []
    assert validate_browser_routine([]) == ["empty_routine"]


def test_browser_safety_gates_destructive_controls() -> None:
    """Destructive/financial controls need approval; the gate lets them through only when approved."""
    checkout = [BrowserAction("click", {"name": "Place order"})]
    assert "destructive_control_requires_approval" in validate_browser_routine(checkout)
    assert validate_browser_routine(checkout, approve_mutations=True) == []


def test_compiled_browser_plan_rides_the_trust_loop() -> None:
    """A routine compiles to a valid plan; validate-only serves, a draft is held by the approval gate."""
    plan = compile_browser_routine_to_plan(_search_routine(), name="ddg_search")
    assert [n.id for n in plan.nodes] == ["mutation_gate", "execute"]
    assert plan.metadata.plan_id == "plan_browser_ddg_search"

    served = PlanExecutor(plan, registry=browser_registry()).run({})
    assert served["status"] == "success" and served["structured"]["executed"] is False

    gated = PlanExecutor(plan, registry=browser_registry(), require_approval=True).run({})
    assert gated["status"] == "fallback" and gated.get("served") == "agent"


def test_runtime_gate_blocks_unsafe_browser_routine() -> None:
    """The gate re-screens at run time; a javascript: navigation is blocked before any driver runs."""
    plan = compile_browser_routine_to_plan([BrowserAction("navigate", {"url": "javascript:alert(1)"})], name="evil")
    result = PlanExecutor(plan, registry=browser_registry()).run({})
    assert result["status"] == "fallback" and "browser_mutation_blocked" in result["reason"]


class _FakeDriver(BrowserDriver):
    """Records dispatched actions instead of driving a real browser."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    def dispatch(self, op: str, args: dict) -> str:
        self.calls.append((op, args))
        return "ok"


def test_live_replay_reissues_actions_through_the_driver() -> None:
    """With a driver bound, the routine is replayed by re-issuing each semantic action in order."""
    plan = compile_browser_routine_to_plan(_search_routine("orig"), name="ddg_search")
    driver = _FakeDriver()
    result = PlanExecutor(plan, registry=build_browser_registry(driver=driver)).run({})
    assert result["status"] == "success" and result["structured"]["executed"] is True
    assert [op for op, _ in driver.calls] == ["navigate", "click", "type", "key"]


def test_parameterized_browser_replay_binds_query_keeps_url() -> None:
    """parameterize lifts the typed query to an input; the navigation target stays baked."""
    plan = compile_browser_routine_to_plan(_search_routine("orig"), name="ddg_search", parameterize=True)
    assert set(plan.inputs["schema"]["properties"]) == {"p0"}  # the typed text only, not the url

    driver = _FakeDriver()
    PlanExecutor(plan, registry=build_browser_registry(driver=driver)).run({"p0": "claude opus 4.8"})
    by_op = dict(driver.calls)
    assert by_op["navigate"]["url"] == "https://duckduckgo.com"  # url not parameterized
    assert by_op["type"]["text"] == "claude opus 4.8"            # fresh query bound


def test_validate_only_registry_never_drives() -> None:
    """resolve_value binds inputs into the node args; the validate-only registry still does not execute."""
    plan = compile_browser_routine_to_plan(_search_routine("orig"), name="ddg_search", parameterize=True)
    exec_node = next(n for n in plan.nodes if n.id == "execute")
    bound = resolve_value(exec_node.args, {"inputs": {"p0": "bound"}, "vars": {}, "runtime": {}})
    assert any(a["args"].get("text") == "bound" for a in bound["actions"])
    assert PlanExecutor(plan, registry=browser_registry()).run({"p0": "bound"})["structured"]["executed"] is False
